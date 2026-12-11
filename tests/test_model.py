from recipeinator.model import INFO_FIELDS, SLUG_MAX, STATUS_VALUES, SOURCE_TYPES, slug_id


def test_slug_basic():
    assert slug_id('"Mo\'s" Clam Chowder', set()) == "mos-clam-chowder"
    assert slug_id("Pie Crust -- Grandma Smith", set()) == "pie-crust-grandma-smith"


def test_slug_collision():
    assert slug_id("Spinach Dip", {"spinach-dip"}) == "spinach-dip-2"
    assert slug_id("Spinach Dip", {"spinach-dip", "spinach-dip-2"}) == "spinach-dip-3"


def test_slug_never_empty():
    assert slug_id("!!!", set()) == "recipe"


def test_slug_folds_accents():
    assert slug_id("Crème brûlée / Easy", set()) == "creme-brulee-easy"


def test_constants():
    assert INFO_FIELDS[0] == "Recipe ID"
    assert INFO_FIELDS[-1] == "Import review"
    assert INFO_FIELDS.index("Cookbooks") < INFO_FIELDS.index("Variant of")
    assert INFO_FIELDS.index("Variant of") < INFO_FIELDS.index("Variant")
    assert INFO_FIELDS.index("Variant") < INFO_FIELDS.index("Captured")
    assert "Do not use" in STATUS_VALUES
    assert "Cookbook" in SOURCE_TYPES and "Recipe book" not in SOURCE_TYPES


def test_slug_length_cap_edges():
    assert SLUG_MAX == 80
    ten_skillets = "-".join(["skillet"] * 10)
    assert len(ten_skillets) == 79
    assert slug_id("Skillet " * 40, set()) == ten_skillets

    assert slug_id("a" * 80 + " b", set()) == "a" * 80
    assert slug_id("a" * 100, set()) == "a" * 80
    assert slug_id("a" * 79 + " b", set()) == "a" * 79
    assert slug_id("a" * 80, set()) == "a" * 80

    # Collision suffix applies after cap
    assert slug_id("Skillet " * 40, {ten_skillets}) == f"{ten_skillets}-2"


def test_slug_windows_reserved_names_and_collisions():
    for name in ("CON", "prn", "Aux", "nul", "com1", "COM9", "lpt1", "LPT9"):
        assert slug_id(name, set()) == f"{name.lower()}-recipe"

    for safe in ("com10", "lpt10", "console", "con-carne"):
        assert slug_id(safe, set()) == safe

    assert slug_id("con", {"con-recipe"}) == "con-recipe-2"
    assert slug_id("con", {"con-recipe", "con-recipe-2"}) == "con-recipe-3"
    # Reserved name exposed after word-boundary cap
    assert slug_id("con " + "a" * 80, set()) == "con-recipe"
