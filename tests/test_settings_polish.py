from __future__ import annotations

import io
from pathlib import Path
import re
from csshelp import css_text
import sqlite3
import zipfile

from fastapi import FastAPI
from fastapi.testclient import TestClient
from fastapi.templating import Jinja2Templates

from recipeinator.backup import resolve_media_dir
from recipeinator.store import open_store
from recipeinator.web import settings_routes
from recipeinator.web.settings_routes import register_settings_routes


def _templates() -> Jinja2Templates:
    templates_dir = Path(settings_routes.__file__).resolve().parent / "templates"
    return Jinja2Templates(directory=str(templates_dir))


def _make_client(tmp_path: Path, *, version: str = "9.9.9-test"):
    db_path = tmp_path / "private-location" / "recipes.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    app = FastAPI(version=version)
    app.state.csrf_token = "test-csrf-token"
    register_settings_routes(app, templates=_templates(), db_path=db_path)
    client = TestClient(app)
    return client, app, db_path


def _seed_recipes(db_path: Path, amount: int) -> None:
    with open_store(db_path):
        pass
    conn = sqlite3.connect(db_path)
    try:
        tables = [
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        ]
        table = None
        for candidate in ("recipes", "recipe"):
            if candidate in tables:
                table = candidate
                break
        if table is None:
            for candidate in tables:
                if "recipe" in candidate.lower():
                    table = candidate
                    break
        assert table is not None
        columns = conn.execute(f'PRAGMA table_info("{table}")').fetchall()
        for index in range(1, amount + 1):
            names: list[str] = []
            values: list[object] = []
            for column in columns:
                _cid, name, col_type, not_null, default, pk = column[:6]
                type_text = (col_type or "").upper()
                if pk and "INT" in type_text:
                    continue
                if default is not None:
                    continue
                if not not_null and not pk:
                    continue
                lower_name = name.lower()
                if "title" in lower_name or "name" in lower_name:
                    value: object = f"Invented Recipe {index}"
                elif "BOOL" in type_text or lower_name.startswith(
                    ("is_", "has_", "show_")
                ):
                    value = 1
                elif "slug" in lower_name or lower_name.endswith("_key"):
                    value = f"invented-{index}"
                elif "INT" in type_text:
                    value = index
                elif (
                    "REAL" in type_text
                    or "FLOA" in type_text
                    or "DOUB" in type_text
                ):
                    value = float(index)
                elif "DATE" in lower_name or "TIME" in lower_name:
                    value = f"2024-01-{index:02d}" if index <= 28 else "2024-01-01"
                elif pk:
                    value = f"invented-{index}"
                else:
                    value = f"Invented {index}"
                names.append(name)
                values.append(value)
            if names:
                placeholders = ", ".join("?" for _ in names)
                quoted_names = ", ".join(f'"{name}"' for name in names)
                conn.execute(
                    f'INSERT INTO "{table}" ({quoted_names}) VALUES ({placeholders})',
                    values,
                )
            else:
                conn.execute(f'INSERT INTO "{table}" DEFAULT VALUES')
        conn.commit()
    finally:
        conn.close()


def _section_html(html: str, section_id: str) -> str:
    match = re.search(
        rf'<section[^>]*id="{re.escape(section_id)}"[^>]*>(.*?)</section>',
        html,
        re.DOTALL,
    )
    assert match is not None
    return match.group(1)


def test_settings_sections_are_polished(tmp_path):
    client, _app, _db_path = _make_client(tmp_path)

    response = client.get("/settings")
    assert response.status_code == 200
    html = response.text

    assert "Rating style (thumbs or stars):" not in html
    assert "Show pictures: On" not in html
    assert "Show pictures: Off" not in html

    for section_id in (
        "home-zip-settings",
        "rating-style-settings",
        "show-pictures-settings",
        "backup-settings",
        "instance-settings",
    ):
        section = _section_html(html, section_id)
        assert "<h2>" in section
        assert section.count("<p") == 1

    home_form_match = re.search(
        r'id="home-zip-form".*?</form>', html, re.DOTALL
    )
    assert home_form_match is not None
    home_form = home_form_match.group(0)
    assert "Save home zip" in home_form
    assert "Clear home zip" in home_form

    backup = _section_html(html, "backup-settings")
    assert "<h2>Backup</h2>" in backup
    assert 'method="post"' in backup
    assert 'action="/settings/backup"' in backup
    assert 'name="csrf_token"' in backup
    assert "Download backup" in backup

    css_match = re.search(r"\.rating-style-form\s*\{[^}]+\}", css_text())
    assert css_match is not None
    assert "border-top" not in css_match.group(0)


def test_instance_section_shows_safe_details(tmp_path):
    client, _app, db_path = _make_client(tmp_path)
    _seed_recipes(db_path, 2)
    with open_store(db_path) as store:
        store.set_home_zip("90210")

    response = client.get("/settings")
    assert response.status_code == 200

    instance = _section_html(response.text, "instance-settings")
    assert "<h2>Instance</h2>" in instance
    assert "9.9.9-test" in instance
    assert "recipes.db" in instance
    assert "Recipe count: 2" in instance
    assert "2 recipes" in instance
    assert str(db_path) not in response.text
    assert "private-location" not in response.text
    assert response.text.count("90210") == 1


def test_backup_post_downloads_zip_of_database_and_pictures(tmp_path):
    client, _app, db_path = _make_client(tmp_path)
    _seed_recipes(db_path, 1)

    media_dir = resolve_media_dir(db_path)
    assert media_dir is not None
    media_dir.mkdir(parents=True, exist_ok=True)
    (media_dir / "invented-photo.jpg").write_bytes(b"invented picture bytes")

    response = client.post(
        "/settings/backup", data={"csrf_token": "test-csrf-token"}
    )

    assert response.status_code == 200
    assert response.headers.get("content-type", "").startswith("application/zip")
    disposition = response.headers.get("content-disposition", "")
    assert re.search(r'filename="recipeinator-backup-\d{8}\.zip"', disposition)

    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        names = archive.namelist()
    assert "recipes.db" in names
    assert "media/invented-photo.jpg" in names


def test_backup_is_post_only(tmp_path):
    client, _app, _db_path = _make_client(tmp_path)

    response = client.get("/settings/backup")

    assert response.status_code == 405


def test_clear_button_in_home_zip_form_still_clears_saved_zip(tmp_path):
    client, _app, db_path = _make_client(tmp_path)
    with open_store(db_path) as store:
        store.set_home_zip("90210")

    response = client.post(
        "/settings",
        data={
            "csrf_token": "test-csrf-token",
            "home_zip": "90210",
            "clear": "1",
        },
    )

    assert response.status_code in {200, 303}
    with open_store(db_path) as store:
        assert store.get_home_zip() is None
