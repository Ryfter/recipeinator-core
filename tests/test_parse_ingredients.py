import pytest

from recipeinator.model import Ingredient
from recipeinator.parse.ingredients import parse_ingredient_line


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        # Prompt examples
        ("3 cloves garlic, minced", Ingredient("3", "cloves", "garlic", "minced")),
        ("2-3 Tbsp. olive oil", Ingredient("2-3", "tbsp", "olive oil", None)),
        ("1 c. sugar", Ingredient("1", "cup", "sugar", None)),
        ("2 cups of milk", Ingredient("2", "cups", "milk", None)),
        ("salt to taste", Ingredient(None, None, "salt to taste", None)),
        (
            "salt and pepper, to taste",
            Ingredient(None, None, "salt and pepper", "to taste"),
        ),
        ("3 large eggs", Ingredient("3", None, "large eggs", None)),
        (
            "1 large onion, peeled, chopped",
            Ingredient("1", None, "large onion", "peeled, chopped"),
        ),
        (
            "1 cup (8 oz) cream cheese",
            Ingredient("1", "cup", "(8 oz) cream cheese", None),
        ),
        # Required test cases
        ("½ cup butter, softened", Ingredient("½", "cup", "butter", "softened")),
        (
            "1 ½ tsp. vanilla extract",
            Ingredient("1 ½", "tsp", "vanilla extract", None),
        ),
        ("1 T butter", Ingredient("1", "tbsp", "butter", None)),
        ("1 t salt", Ingredient("1", "tsp", "salt", None)),
        ("500g plain flour", Ingredient("500", "g", "plain flour", None)),
        ("250 ml milk", Ingredient("250", "ml", "milk", None)),
        ("8 oz cream cheese", Ingredient("8", "oz", "cream cheese", None)),
        ("2 lbs ground beef", Ingredient("2", "lb", "ground beef", None)),
        ("1 pkg yeast", Ingredient("1", "package", "yeast", None)),
        (
            "1 (15 oz) can black beans, drained and rinsed",
            Ingredient("1 (15 oz)", "can", "black beans", "drained and rinsed"),
        ),
        # Additional fraction, range, unit, bullet, comma & edge cases
        ("1 1/2 cups flour", Ingredient("1 1/2", "cups", "flour", None)),
        ("1½ cups flour", Ingredient("1½", "cups", "flour", None)),
        ("1⁄2 cup cocoa", Ingredient("1⁄2", "cup", "cocoa", None)),
        ("2 to 3 cloves garlic", Ingredient("2 to 3", "cloves", "garlic", None)),
        ("2–3 tsp salt", Ingredient("2–3", "tsp", "salt", None)),
        ("2—3 tsp salt", Ingredient("2—3", "tsp", "salt", None)),
        ("2 garlic", Ingredient("2", None, "garlic", None)),
        ("2 fl. oz. water", Ingredient("2", "fl oz", "water", None)),
        ("4 fluid ounces cream", Ingredient("4", "fl oz", "cream", None)),
        ("1.5 kg potatoes", Ingredient("1.5", "kg", "potatoes", None)),
        ("2 litres stock", Ingredient("2", "l", "stock", None)),
        ("1 pt heavy cream", Ingredient("1", "pt", "heavy cream", None)),
        ("2 quarts broth", Ingredient("2", "qt", "broth", None)),
        ("1 gallon cider", Ingredient("1", "gal", "cider", None)),
        ("2 pkgs active dry yeast", Ingredient("2", "packages", "active dry yeast", None)),
        ("1 pkt gelatin", Ingredient("1", "package", "gelatin", None)),
        ("2 pinches nutmeg", Ingredient("2", "pinches", "nutmeg", None)),
        ("- \xa0 2 cups  OF  water", Ingredient("2", "cups", "water", None)),
        ("•1 cup oats", Ingredient("1", "cup", "oats", None)),
        (
            "1 cup butter (unsalted, softened), diced",
            Ingredient("1", "cup", "butter (unsalted, softened)", "diced"),
        ),
        # Unit rejected when no name remains after it
        ("2 cloves", Ingredient("2", None, "cloves", None)),
        ("2 cloves, whole", Ingredient("2", None, "cloves", "whole")),
        # Empty name fallback
        ("2", Ingredient(None, None, "2", None)),
        # Leading comma: do not split when left side is empty
        (", minced", Ingredient(None, None, ", minced", None)),
        # Non-unit attached to leading digits stays part of name
        ("2% milk", Ingredient(None, None, "2% milk", None)),
    ],
)
def test_parse_ingredient_line(line: str, expected: Ingredient) -> None:
    assert parse_ingredient_line(line) == expected


@pytest.mark.parametrize("bad_line", ["", "  ", "\t\xa0 ", "•  "])
def test_parse_ingredient_line_empty_raises(bad_line: str) -> None:
    with pytest.raises(ValueError):
        parse_ingredient_line(bad_line)
