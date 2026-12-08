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
