import html

from fastapi.testclient import TestClient

from recipeinator.ai_providers import ProviderConfig
from recipeinator.store import open_store
from recipeinator.web import create_app

PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89"
       b"\x00\x00\x00\nIDATx\x9cc\x00\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82")
TEXT = "Test Punch\n\nIngredients\n2 cups apple cider\n1 cup ginger ale\n\nInstructions\nStir together.\nServe cold.\n"


class Fake:
    def __init__(self):
        self.images = []

    def complete(self, prompt, *, images=()):
        self.images.extend(images)
        return TEXT


def build(tmp_path, url="http://127.0.0.1:1234/v1"):
    fake = Fake()
    app = create_app(tmp_path / "r.db", ai_providers=(ProviderConfig("p", "Model", url, "m"),),
                     ai_supplier_factory=lambda provider, key: fake)
    return TestClient(app), app.state.csrf_token, fake, tmp_path / "r.db"


def post(client, token, data=PNG, **fields):
    return client.post("/import/photo", data={"csrf_token": token, "reader": "p", **fields},
                       files={"photo": ("card.png", data, "image/png")})


def test_photo_to_review_then_save(tmp_path):
    client, token, fake, db = build(tmp_path)
    assert "/import/photo" in client.get("/import").text
    page = post(client, token)
    assert page.status_code == 200 and "apple cider" in page.text and "Save selected" in page.text
    assert fake.images and not fake.images[0].exists()  # temporary photo removed
    markdown = html.unescape(page.text.split('aria-label="Recipe 1">')[1].split("</textarea>")[0])
    saved = client.post("/import/files/save", follow_redirects=False,
                        data={"csrf_token": token, "count": "1", "keep-0": "1", "markdown-0": markdown})
    assert saved.status_code == 303
    with open_store(db) as store:
        assert len(store.list_recipes()) == 1


def test_not_an_image_is_refused(tmp_path):
    client, token, fake, _ = build(tmp_path)
    assert post(client, token, data=b"").status_code == 400
    assert not fake.images


def test_outside_provider_needs_confirmation(tmp_path):
    client, token, fake, _ = build(tmp_path, "https://api.example.com/v1")
    assert "api.example.com" in post(client, token).text and not fake.images
    assert "Save selected" in post(client, token, confirm_cloud="1", remember="1").text
    fake.images.clear()
    assert "Save selected" in post(client, token).text  # remembered


def test_import_page_takes_documents_and_several_files(tmp_path):
    client, token, _, _ = build(tmp_path)
    files = [("file", (f"Test Punch {n}.txt", TEXT.encode(), "text/plain")) for n in (1, 2)]
    page = client.post("/import", data={"csrf_token": token}, files=files)
    assert page.status_code == 200 and 'name="markdown-1"' in page.text


def test_rtf_and_gif_have_converters():
    from recipeinator.plugins.registry import discover

    registry = discover()
    for ext in (".rtf", ".gif", ".webp", ".doc", ".docx", ".pdf", ".txt", ".jpg", ".png"):
        assert registry.converters_for(ext), ext


def test_model_failure_falls_back_and_says_why(tmp_path, monkeypatch):
    from recipeinator.web import photo_routes

    class Broken:
        def complete(self, prompt, *, images=()):
            raise RuntimeError("HTTP 400: insufficient system resources")

    real = photo_routes.read_text
    monkeypatch.setattr(photo_routes, "find_tesseract", lambda: "tesseract")
    monkeypatch.setattr(photo_routes, "read_text", lambda p, provider, *a: TEXT if provider is None else real(p, provider, *a))
    app = create_app(tmp_path / "r.db", ai_providers=(ProviderConfig("p", "M", "http://127.0.0.1:1/v1", "m"),),
                     ai_supplier_factory=lambda provider, key: Broken())
    page = post(TestClient(app), app.state.csrf_token).text
    assert "more memory" in page and "basic reader" in page and "from a photo" in page


def _token(page):
    return page.text.split('name="upload_token" value="')[1].split('"')[0]


def test_files_are_kept_while_approving_an_outside_computer(tmp_path):
    client, token, fake, _ = build(tmp_path, "https://api.example.com/v1")
    first = client.post("/import/photo", data={"csrf_token": token, "reader": "p"},
                        files=[("photo", ("a.png", PNG, "image/png")), ("photo", ("b.png", PNG, "image/png"))])
    assert "Files ready (2)" in first.text and 'type="file"' not in first.text and not fake.images
    # Approving sends no files at all: the kept ones are used, once.
    done = client.post("/import/photo", data={"csrf_token": token, "reader": "p", "confirm_cloud": "1",
                                              "upload_token": _token(first)})
    assert "Save selected" in done.text and len(fake.images) == 2
    again = client.post("/import/photo", data={"csrf_token": token, "reader": "p", "confirm_cloud": "1",
                                               "upload_token": _token(first)})
    assert again.status_code == 400  # the kept files were used up, nothing is silently re-sent


def _awake(monkeypatch, up):
    from recipeinator.aisettings import clear_probe_cache
    from recipeinator.web import photo_routes
    clear_probe_cache()
    monkeypatch.setattr(photo_routes, "awake_map", lambda providers, **kw: {p.id: up for p in providers})
    real = photo_routes.pick
    monkeypatch.setattr(photo_routes, "pick", lambda providers, preferred="", **kw: real(providers, preferred, probe=lambda p: up))


def test_import_page_photos_use_the_awake_computer_without_asking(tmp_path, monkeypatch):
    _awake(monkeypatch, True)
    client, token, fake, db = build(tmp_path, "http://other-pc.example.ts.net:1234/v1")
    done = client.post("/import", data={"csrf_token": token},
                       files=[("file", ("a.png", PNG, "image/png")), ("file", ("b.png", PNG, "image/png"))])
    # No computer to choose and no approval for your own network: it just reads them.
    assert "Save selected" in done.text and len(fake.images) == 2
    with open_store(db) as store:
        assert store.get_setting("photo_last_reader") == "p"


def test_import_page_photos_ask_once_and_keep_files_when_nothing_is_awake(tmp_path, monkeypatch):
    _awake(monkeypatch, False)
    client, token, fake, _ = build(tmp_path, "http://other-pc.example.ts.net:1234/v1")
    asked = client.post("/import", data={"csrf_token": token},
                        files=[("file", ("a.png", PNG, "image/png")), ("file", ("b.png", PNG, "image/png"))])
    assert "No computer with a reader is awake" in asked.text and "Files ready (2)" in asked.text and not fake.images
    pick_one = client.post("/import/photo", data={"csrf_token": token, "reader": "p",
                                                  "upload_token": _token(asked)})
    assert "Save selected" in pick_one.text and len(fake.images) == 2
