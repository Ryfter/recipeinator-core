"""Import with a cookbook: tag the first page's lines, apply to the batch, save, and reuse next time."""

from __future__ import annotations

from html.parser import HTMLParser

from fastapi.testclient import TestClient

from recipeinator import cookbooks
from recipeinator.format import parse_markdown
from recipeinator.store import open_store
from recipeinator.web import create_app

HAM_LOAF = """MAIN DISHES
Ham Loaf
MARJORIE PELL
1 lb. ground ham
1 lb. ground pork
2 eggs
1 c. cracker crumbs
Mix all together and shape into a loaf.
Bake at 350 for 1 1/2 hours.
Serves 8
"""

CHICKEN_BAKE = """MAIN DISHES
Chicken Bake
ROSE ANN VOSS
2 c. cooked chicken
1 can cream of celery soup
1 c. cooked rice
Mix and bake at 350 for 1 hour.
Serves 6
"""

TUNA_CASSEROLE = """MAIN DISHES
Tuna Casserole
EDNA FAIRLEY
1 can tuna
2 c. cooked noodles
1 can cream of mushroom soup
Stir together and bake 30 minutes.
Serves 4
"""


class Form(HTMLParser):
    """The fields of the review form, as a browser would send them (checked boxes, selected options)."""

    def __init__(self) -> None:
        super().__init__()
        self.fields: dict[str, str] = {}
        self._select: str | None = None
        self._textarea: str | None = None
        self._in_form = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "form" and a.get("action") == "/import/files/save":
            self._in_form = True
        if not self._in_form:
            return
        if tag == "input" and a.get("name"):
            if a.get("type") != "checkbox" or "checked" in a:
                self.fields[a["name"]] = a.get("value") or ""
        elif tag == "select":
            self._select = a.get("name")
        elif tag == "option" and self._select and "selected" in a:
            self.fields[self._select] = a.get("value") or ""
        elif tag == "textarea":
            self._textarea = a.get("name")
            self.fields[self._textarea] = ""

    def handle_endtag(self, tag):
        if tag == "form":
            self._in_form = False
        elif tag == "select":
            self._select = None
        elif tag == "textarea":
            self._textarea = None

    def handle_data(self, data):
        if self._textarea:
            self.fields[self._textarea] += data


def fields(page: str) -> dict[str, str]:
    parser = Form()
    parser.feed(page)
    return parser.fields


def build(tmp_path):
    app = create_app(tmp_path / "r.db")
    return TestClient(app), app.state.csrf_token, tmp_path / "r.db"


def upload(client, token, pages, **form):
    files = [("file", (f"{name}.txt", text.encode(), "text/plain")) for name, text in pages]
    return client.post("/import", data={"csrf_token": token, **form}, files=files)


def test_import_page_offers_a_cookbook_and_keeps_the_busy_button(tmp_path):
    client, _, _ = build(tmp_path)
    page = client.get("/import").text
    assert 'name="cookbook"' in page and "A new cookbook" in page and 'name="cookbook_isbn"' in page
    assert 'data-busy="Reading your files.' in page and '<button type="submit">Import</button>' in page


def test_a_wrong_isbn_is_refused_and_the_files_are_kept(tmp_path):
    client, token, _ = build(tmp_path)
    page = upload(client, token, [("ham", HAM_LOAF)], cookbook="new",
                  cookbook_title="Maple Grove Kitchen", cookbook_isbn="978-0-306-40615-8")
    assert page.status_code == 400
    assert "ISBN is not right" in page.text and 'name="upload_token"' in page.text
    assert 'value="Maple Grove Kitchen"' in page.text


def test_tag_apply_save_then_the_next_import_knows_the_book(tmp_path):
    client, token, db = build(tmp_path)
    page = upload(client, token, [("ham", HAM_LOAF), ("chicken", CHICKEN_BAKE)], cookbook="new",
                  cookbook_title="Maple Grove Kitchen", cookbook_isbn="0-306-40615-2")
    assert page.status_code == 200
    assert "Apply to the other 1 file" in page.text
    assert '<label for="role-2">MARJORIE PELL</label>' in page.text

    form = fields(page.text)
    form.update({"role-0": "ignore", "role-1": "title", "role-2": "submitter"})
    applied = client.post("/import/files/layout", data=form)
    assert applied.status_code == 200
    form = fields(applied.text)
    recipes = [parse_markdown(form[k]) for k in sorted(form) if k.startswith("markdown-") and form[k]]
    by_title = {r.title: r for r in recipes}
    assert set(by_title) == {"Ham Loaf", "Chicken Bake"}
    assert by_title["Chicken Bake"].info["Shared by"] == "ROSE ANN VOSS"
    assert by_title["Ham Loaf"].info["Servings"] == "8"
    assert by_title["Chicken Bake"].info["Book"] == "Maple Grove Kitchen (ISBN 0306406152)"
    assert form["role-0"] == "ignore"  # the corrections stay shown

    saved = client.post("/import/files/save", data=form, follow_redirects=False)
    assert saved.status_code == 303
    with open_store(db) as store:
        [book] = cookbooks.list_cookbooks(store)
        assert book.title == "Maple Grove Kitchen" and book.isbn == "0306406152" and book.rules
        assert cookbooks.count_examples(store) == 2
        rows = store.list_recipes()
        assert {row.title for row in rows} == {"Ham Loaf", "Chicken Bake"}
        assert all(store.get(row.recipe_id).info.get("Book", "").startswith("Maple Grove Kitchen") for row in rows)
        assert all("Cookbooks" not in store.get(row.recipe_id).info for row in rows)

    settings = client.get("/settings").text
    assert "Corrected examples saved: 2" in settings

    again = upload(client, token, [("tuna", TUNA_CASSEROLE)], cookbook=str(book.id))
    form = fields(again.text)
    recipe = parse_markdown(form["markdown-0"])
    assert recipe.title == "Tuna Casserole"
    assert recipe.info["Shared by"] == "EDNA FAIRLEY"
    assert "(layout taught)" in client.get("/import").text


def test_saving_without_a_cookbook_still_keeps_the_example(tmp_path):
    client, token, db = build(tmp_path)
    plain = "Bean Soup\nMarjorie Pell\n1 c. beans\n2 c. water\n1 tsp. salt\nSoak overnight. Cook 2 hours.\nServes 4\n"
    page = upload(client, token, [("beans", plain)])
    form = fields(page.text)
    assert "Apply to this file" in page.text
    assert client.post("/import/files/save", data=form, follow_redirects=False).status_code == 303
    with open_store(db) as store:
        assert cookbooks.count_examples(store) == 1
        assert cookbooks.list_cookbooks(store) == []
