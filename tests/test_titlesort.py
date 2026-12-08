from recipeinator.format import render_markdown
from recipeinator.model import Ingredient, Recipe
from recipeinator.store import open_store
from recipeinator.titlesort import title_key


def test_punctuation_is_ignored():
    assert title_key("\"Mo's\" Clam Chowder") == "mos clam chowder"
    assert title_key("Mo\u2019s Clam Chowder") == "mos clam chowder"
    assert title_key("Sweet-and-Sour Pork") == "sweet and sour pork"


def test_list_order(tmp_path):
    titles = ["Zucchini Bread", "\"Mo's\" Clam Chowder", "(Aunt) Apple Pie", "Meatloaf", "Nut Bars"]
    with open_store(tmp_path / "r.db") as store:
        for number, title in enumerate(titles):
            recipe = Recipe(title=title, recipe_id=f"r{number}", info={"Recipe ID": f"r{number}"},
                            ingredients=[Ingredient("1", "cup", "water", None)], instructions=["Stir."])
            assert not store.add_markdown(render_markdown(recipe))
        names = [row.title for row in store.list_recipes()]
        assert names == ["(Aunt) Apple Pie", "Meatloaf", "\"Mo's\" Clam Chowder", "Nut Bars", "Zucchini Bread"]
        assert [row.title for row in store.list_recipes(descending=True)] == names[::-1]
