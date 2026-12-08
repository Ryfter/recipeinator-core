"""Inline scripts on the main pages must be valid JavaScript (a syntax slip silently breaks a page)."""

from __future__ import annotations

import re
import shutil
import subprocess

import pytest
from fastapi.testclient import TestClient

from recipeinator.format import render_markdown
from recipeinator.model import Ingredient, Recipe
from recipeinator.store import open_store
from recipeinator.web import create_app

NODE = shutil.which("node")
SCRIPT_RE = re.compile(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", re.DOTALL | re.IGNORECASE)


def _recipe(recipe_id: str, title: str) -> str:
    return render_markdown(
        Recipe(
            title=title,
            recipe_id=recipe_id,
            info={"Category": "Dinner", "Flag": "Thumbs up", "Rating": "4", "Made": "2026-10-01"},
            ingredients=[Ingredient(amount="1", unit="cup", name="flour", preparation=None)],
            instructions=["Mix.", "Bake."],
        )
    )


@pytest.mark.skipif(NODE is None, reason="node is not installed")
@pytest.mark.parametrize(
    "path",
    ["/", "/settings", "/top", "/same-name", "/import", "/recipes/soup-one", "/recipes/soup-one/print"],
)
def test_inline_scripts_parse(tmp_path, path):
    db = tmp_path / "t.db"
    with open_store(db) as store:
        assert store.add_markdown(_recipe("soup-one", "Soup")) == []
        assert store.add_markdown(_recipe("soup-two", "Soup")) == []
    client = TestClient(create_app(db))
    resp = client.get(path)
    assert resp.status_code == 200
    for i, script in enumerate(SCRIPT_RE.findall(resp.text)):
        if not script.strip():
            continue
        out = subprocess.run(
            [NODE, "--check", "--input-type=commonjs", "-"],
            input=script,
            text=True,
            capture_output=True,
            timeout=30,
        )
        assert out.returncode == 0, f"{path} script #{i}: {out.stderr[:400]}"
