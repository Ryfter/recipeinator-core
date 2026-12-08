"""Route-level tests for the share-size guard on POST /export."""

from __future__ import annotations

from typing import Any
import io
import json
from pathlib import Path
import random
import re
import struct
import zipfile
import zlib

from fastapi.testclient import TestClient

from recipeinator import share_size
from recipeinator.format import render_markdown
from recipeinator.media import MediaStore, clean_image
from recipeinator.model import Ingredient, Recipe
from recipeinator.store import open_store
from recipeinator.web import create_app


def _png_bytes(width: int = 192, height: int = 192, *, seed: int = 1234) -> bytes:
    """Generate valid PNG bytes (incompressible noise) with the stdlib only."""
    rng = random.Random(seed)
    raw = bytearray()
    for _y in range(height):
        raw.append(0)
        raw.extend(rng.randbytes(width * 3))

    def chunk(kind: bytes, data: bytes) -> bytes:
        body = kind + data
        return (
            struct.pack(">I", len(data))
            + body
            + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)
        )

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(bytes(raw)))
        + chunk(b"IEND", b"")
    )


def _create_recipe(
    db_path: Path, media_dir: Path, recipe_id: str = "tomato-soup"
) -> str:
    recipe = Recipe(
        title="Tomato Soup",
        recipe_id=recipe_id,
        info={"Recipe ID": recipe_id, "Category": "Soup", "Servings": "4"},
        ingredients=[
            Ingredient(amount="1", unit="cup", name="tomatoes", preparation=None)
        ],
        instructions=["Simmer the tomatoes gently."],
        story="A simple invented soup for export tests.",
        picture=None,
        notes=None,
        source_note=None,
        ingredient_groups={},
        instruction_groups={},
    )
    cleaned, _ext = clean_image(_png_bytes())
    with open_store(db_path) as store:
        problems = store.add_markdown(render_markdown(recipe))
        assert not problems, problems
        rel_path = MediaStore(media_dir).save(recipe_id, cleaned)
        store.add_picture(recipe_id, rel_path)
    return recipe_id


def _setup(tmp_path: Path) -> tuple[TestClient, Any, str]:
    db_path = tmp_path / "recipes.db"
    media_dir = tmp_path / "media"
    recipe_id = _create_recipe(db_path, media_dir)
    app = create_app(db_path, media_dir=media_dir)
    return TestClient(app), app, recipe_id


def _post_export(client: TestClient, app: Any, recipe_id: str, **extra: str):
    data: dict[str, str] = {"csrf_token": app.state.csrf_token, "ids": recipe_id}
    data.update(extra)
    return client.post("/export", data=data)


def _zip_names(data: bytes) -> list[str]:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        return zf.namelist()


def _recipe_payload(data: bytes, recipe_id: str) -> dict[str, Any]:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        return json.loads(zf.read(f"recipes/{recipe_id}.json").decode("utf-8"))


def _has_pictures(data: bytes) -> bool:
    return any(name.startswith("pictures/") for name in _zip_names(data))


def test_export_include_pictures_controls_pictures_under_limit(tmp_path: Path) -> None:
    client, app, recipe_id = _setup(tmp_path)

    included = _post_export(client, app, recipe_id)
    assert included.status_code == 200
    assert included.headers["content-type"].startswith("application/zip")
    assert _has_pictures(included.content)
    ext = _recipe_payload(included.content, recipe_id)["recipeinatorExtension"]
    assert ext.get("pictures")

    excluded = _post_export(client, app, recipe_id, include_pictures="0")
    assert excluded.status_code == 200
    assert excluded.headers["content-type"].startswith("application/zip")
    assert not _has_pictures(excluded.content)
    ext = _recipe_payload(excluded.content, recipe_id)["recipeinatorExtension"]
    assert not ext.get("pictures")

    explicit = _post_export(client, app, recipe_id, include_pictures="1")
    assert explicit.status_code == 200
    assert _has_pictures(explicit.content)

    query = client.post(
        "/export?include_pictures=0",
        data={"csrf_token": app.state.csrf_token, "ids": recipe_id},
    )
    assert query.status_code == 200
    assert not _has_pictures(query.content)

    missing = client.post("/export", data={"csrf_token": app.state.csrf_token})
    assert missing.status_code == 400


def test_export_over_limit_renders_result_and_without_pictures_fits(
    tmp_path: Path, monkeypatch: Any
) -> None:
    client, app, recipe_id = _setup(tmp_path)

    included = _post_export(client, app, recipe_id)
    excluded = _post_export(client, app, recipe_id, include_pictures="0")
    assert len(excluded.content) < len(included.content)

    limit = (len(excluded.content) + len(included.content)) // 2
    assert len(excluded.content) < limit < len(included.content)
    monkeypatch.setattr(share_size, "SHARE_ZIP_LIMIT_BYTES", limit)

    over = _post_export(client, app, recipe_id)
    assert over.status_code == 200
    assert "text/html" in over.headers["content-type"]
    assert "Export again without pictures" in over.text
    assert "over the share size limit" in over.text
    assert f"{limit} bytes" in over.text

    download_match = re.search(r'href="(/export/download/[^"]+)"', over.text)
    assert download_match is not None
    download = client.get(download_match.group(1))
    assert download.status_code == 200
    assert download.headers["content-type"].startswith("application/zip")
    assert _has_pictures(download.content)

    forms = list(
        re.finditer(
            r'<form method="post" action="([^"]*)">(.*?)</form>',
            over.text,
            flags=re.S,
        )
    )
    chosen = next(
        (m for m in forms if 'name="include_pictures"' in m.group(2)), None
    )
    assert chosen is not None
    action = chosen.group(1)
    form_html = chosen.group(2)
    fields = dict(re.findall(r'name="([^"]+)" value="([^"]*)"', form_html))
    assert fields.get("include_pictures") == "0"
    assert fields.get("ids") == recipe_id

    again = client.post(action, data=fields)
    assert again.status_code == 200
    assert again.headers["content-type"].startswith("application/zip")
    assert not _has_pictures(again.content)
    assert "recipeinator-export-" in again.headers.get("content-disposition", "")


def test_public_export_include_pictures_overrides_public_pictures(
    tmp_path: Path,
) -> None:
    client, app, recipe_id = _setup(tmp_path)

    public_included = _post_export(
        client, app, recipe_id, public="1", public_pictures="1"
    )
    assert public_included.status_code == 200
    assert _has_pictures(public_included.content)

    public_excluded = _post_export(
        client,
        app,
        recipe_id,
        public="1",
        public_pictures="1",
        include_pictures="0",
    )
    assert public_excluded.status_code == 200
    assert not _has_pictures(public_excluded.content)

    public_default = _post_export(client, app, recipe_id, public="1")
    assert public_default.status_code == 200
    assert not _has_pictures(public_default.content)
