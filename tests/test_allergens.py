from recipeinator.allergens import FAMILIES, PACKAGED, check


def test_families_include_common_terms():
    expected = {
        "milk": ["milk", "butter", "cream", "cheese", "parmesan", "yogurt", "whey", "casein", "ghee", "buttermilk", "sour cream", "half and half"],
        "egg": ["egg", "mayonnaise", "meringue", "aioli"],
        "peanut": ["peanut", "satay", "peanut butter"],
        "tree nut": ["almond", "walnut", "pecan", "cashew", "pistachio", "hazelnut", "macadamia", "pine nut", "marzipan", "praline", "pesto"],
        "wheat/gluten": ["wheat", "gluten", "flour", "bread", "breadcrumb", "pasta", "noodle", "soy sauce", "barley", "rye", "cracker", "couscous", "seitan"],
        "soy": ["soy", "tofu", "edamame", "miso", "tempeh", "soy sauce"],
        "fish": ["fish", "anchovy", "salmon", "tuna", "cod", "worcestershire", "fish sauce", "caesar dressing"],
        "shellfish": ["shellfish", "shrimp", "prawn", "crab", "lobster", "clam", "mussel", "oyster", "scallop", "crawfish", "squid"],
        "sesame": ["sesame", "tahini", "hummus"],
    }
    for family, words in expected.items():
        for word in words:
            assert word in FAMILIES[family]


def test_packaged_words():
    for word in ["sauce", "broth", "stock", "bouillon", "seasoning", "mix", "dressing", "soup", "sausage", "chocolate", "margarine", "spread", "marinade", "paste", "can", "canned", "store-bought", "packaged", "prepared"]:
        assert word in PACKAGED


def test_plural_matches_but_eggplant_does_not():
    eggs = check(["eggs"], ["egg"])
    assert len(eggs.hits) == 1
    assert eggs.hits[0].ingredient == "eggs"
    assert eggs.hits[0].matched == "egg"
    assert check(["eggplant"], ["egg"]).hits == ()


def test_case_insensitive_matching():
    result = check(["Butter"], ["MILK"])
    assert len(result.hits) == 1
    assert result.hits[0].matched == "butter"


def test_family_aliases():
    assert check(["butter"], ["dairy"]).hits
    assert check(["flour"], ["gluten"]).hits
    assert check(["bread"], ["wheat"]).hits
    assert check(["shrimp"], ["seafood"]).hits
    assert check(["salmon"], ["seafood"]).hits
    assert check(["almond"], ["nuts"]).hits
    assert check(["peanut butter"], ["nuts"]).hits


def test_milk_exceptions():
    assert check(["coconut milk"], ["milk"]).hits == ()
    assert check(["almond milk"], ["milk"]).hits == ()
    assert check(["cocoa butter"], ["milk"]).hits == ()
    assert check(["peanut butter"], ["milk"]).hits == ()
    assert check(["peanut butter"], ["peanut"]).hits
    almond = check(["almond milk"], ["tree nut"])
    assert len(almond.hits) == 1
    assert almond.hits[0].matched == "almond"


def test_custom_allergy_matches_itself():
    assert check(["kiwis"], ["kiwi"]).hits
    assert check(["kiwi fruit"], ["kiwi"]).hits
    assert check(["banana"], ["kiwi"]).hits == ()


def test_unsure_lists_packaged_ingredients_that_did_not_hit():
    result = check(["chicken broth", "rice"], ["milk"])
    assert result.hits == ()
    assert result.unsure == ("chicken broth",)

    hit = check(["soy sauce"], ["soy"])
    assert hit.hits
    assert hit.unsure == ()


def test_whole_word_matching_for_families():
    assert check(["mayonnaise"], ["egg"]).hits
    assert check(["pine nuts"], ["tree nut"]).hits
    assert check(["breadcrumbs"], ["wheat/gluten"]).hits
    assert check(["worcestershire sauce"], ["fish"]).hits
