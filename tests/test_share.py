"""Tests for recipeinator.share export/import zip handling."""

from __future__ import annotations

import io
import json
from pathlib import Path
import struct
import subprocess
import sys
import zipfile
import zlib

import pytest

from recipeinator.format import parse_markdown, render_markdown
from recipeinator.model import Ingredient, Recipe
from recipeinator.prompts import redaction_pattern, redaction_terms
from recipeinator.share import (
    DEFAULT_LIMITS,
    EXTENSION_KEY,
    FORMAT_NAME,
    FORMAT_VERSION,
    MAX_ITEMS,
    MAX_TEXT,
    ImportBundle,
    ImportItem,
    ImportResult,
    ShareError,
    ShareLimits,
    apply_import,
    export_zip,
    public_copy,
    public_id,
    recipe_from_json,
    recipe_to_json,
    read_zip,
)
from recipeinator.store import open_store


def _make_recipe(
    recipe_id: str = "maple-oat-bars",
    title: str = "Maple Oat Bars",
    *,
    info: dict[str, str] | None = None,
    ingredients: list[Ingredient] | None = None,
    instructions: list[str] | None = None,
    story: str | None = None,
    picture: str | None = None,
    notes: str | None = None,
    source_note: str | None = None,
    ingredient_groups: dict[int, str] | None = None,
    instruction_groups: dict[int, str] | None = None,
) -> Recipe:
    full_info: dict[str, str] = {"Recipe ID": recipe_id}
    if info:
        full_info.update(info)
    return Recipe(
        title=title,
        recipe_id=recipe_id,
        info=full_info,
        ingredients=ingredients
        or [
            Ingredient("2", "cups", "rolled oats", "toasted"),
            Ingredient("1/2", "cup", "maple syrup", None),
        ],
        instructions=instructions
        or [
            "Heat oven to 350 F.",
            "Stir oats and syrup, press into pan, and bake 20 minutes.",
        ],
        story=story,
        picture=picture,
        notes=notes,
        source_note=source_note,
        ingredient_groups=ingredient_groups or {},
        instruction_groups=instruction_groups or {},
    )


def _zip_from_entries(
    entries: list[tuple[str, bytes]],
    *,
    compression: int = zipfile.ZIP_DEFLATED,
) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=compression) as zf:
        for name, data in entries:
            zf.writestr(name, data)
    return buf.getvalue()


def _valid_manifest(ids: list[str], *, public: bool = False) -> bytes:
    return json.dumps(
        {
            "format": FORMAT_NAME,
            "version": FORMAT_VERSION,
            "public": public,
            "exported": "2026-12-05",
            "count": len(ids),
            "recipes": ids,
        }
    ).encode("utf-8")


# ---------------------------------------------------------------------------
# Module isolation & constants
# ---------------------------------------------------------------------------


def test_share_imports_without_web_stack() -> None:
    code = """
import sys
for mod in ("fastapi", "starlette", "uvicorn", "jinja2"):
    sys.modules[mod] = None
import recipeinator.share
print("ok")
"""
    res = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip() == "ok"


def test_pinned_constants_and_defaults() -> None:
    assert EXTENSION_KEY == "recipeinatorExtension"
    assert FORMAT_NAME == "recipeinator-share"
    assert FORMAT_VERSION == 1
    assert MAX_TEXT == 20_000
    assert MAX_ITEMS == 500
    assert DEFAULT_LIMITS == ShareLimits(
        max_zip_bytes=20 * 1024 * 1024,
        max_entries=2000,
        max_entry_bytes=1024 * 1024,
        max_total_bytes=64 * 1024 * 1024,
    )


# ---------------------------------------------------------------------------
# recipe_to_json and recipe_from_json
# ---------------------------------------------------------------------------


def test_recipe_json_shape_times_author_and_picture_omitted() -> None:
    rec = _make_recipe(
        "citrus-braise",
        "Citrus Braise",
        info={
            "Source type": "Video",
            "Creator": "Chef Marco",
            "Source": "https://example.com/video",
            "Servings": "6",
            "Prep time": "20 minutes",
            "Cook time": "3 hours 30 minutes",
            "Total time": "about 4 hours",
            "Category": "Dinner",
            "Cuisine": "Mediterranean",
            "Tags": "braise, citrus",
            "Cookbooks": "Winter Table",
            "Status": "Regular rotation",
        },
        story="Bright winter braise.",
        picture="images/citrus-braise.jpg",
        ingredients=[
            Ingredient("3", "lb", "chuck roast", "patted dry"),
            Ingredient(None, None, "kosher salt", "to taste"),
            Ingredient("2", None, "oranges", None),
        ],
        ingredient_groups={0: "Roast", 2: "Finish"},
        instructions=[
            "Pat meat dry and season.",
            "Sear roast on all sides.",
            "Squeeze orange juice over top.",
        ],
        instruction_groups={1: "Braise", 2: "Serve"},
        notes="Even better the next day.",
        source_note="Adapted from episode 12.",
    )

    doc = recipe_to_json(rec)
    assert doc["@context"] == "https://schema.org"
    assert doc["@type"] == "Recipe"
    assert doc["identifier"] == "citrus-braise"
    assert doc["name"] == "Citrus Braise"
    assert doc["description"] == "Bright winter braise."
    assert doc["recipeYield"] == "6"
    assert doc["recipeCategory"] == "Dinner"
    assert doc["recipeCuisine"] == "Mediterranean"
    assert doc["keywords"] == "braise, citrus"
    assert doc["prepTime"] == "PT20M"
    assert doc["cookTime"] == "PT3H30M"
    assert "totalTime" not in doc
    assert doc["author"] == {"@type": "Person", "name": "Chef Marco"}
    assert doc["recipeIngredient"] == [
        "3 lb chuck roast, patted dry",
        "kosher salt, to taste",
        "2 oranges",
    ]
    assert doc["recipeInstructions"] == [
        {"@type": "HowToStep", "text": "Pat meat dry and season."},
        {
            "@type": "HowToSection",
            "name": "Braise",
            "itemListElement": [
                {"@type": "HowToStep", "text": "Sear roast on all sides."}
            ],
        },
        {
            "@type": "HowToSection",
            "name": "Serve",
            "itemListElement": [
                {"@type": "HowToStep", "text": "Squeeze orange juice over top."}
            ],
        },
    ]

    ext = doc[EXTENSION_KEY]
    assert ext["version"] == 1
    assert "Recipe ID" not in ext["info"]
    assert ext["info"]["Total time"] == "about 4 hours"
    assert ext["ingredientGroups"] == [
        {"start": 0, "label": "Roast"},
        {"start": 2, "label": "Finish"},
    ]
    assert "picture" not in doc and "picture" not in ext

    rebuilt = recipe_from_json(json.loads(json.dumps(doc)))
    assert rebuilt.picture is None
    rec_no_pic = Recipe(**{**rec.__dict__, "picture": None})
    assert render_markdown(rebuilt) == render_markdown(rec_no_pic)


@pytest.mark.parametrize(
    ("raw_time", "expected"),
    [
        ("20 minutes", "PT20M"),
        ("1 minute", "PT1M"),
        ("45 MIN", "PT45M"),
        ("15 mins", "PT15M"),
        ("1 hour", "PT1H"),
        ("2 hrs", "PT2H"),
        ("3 HR", "PT3H"),
        ("3 hours 30 minutes", "PT3H30M"),
        ("1 hr 5 mins", "PT1H5M"),
        ("about 20 minutes", None),
        ("1.5 hours", None),
        ("20-30 minutes", None),
        ("overnight", None),
    ],
)
def test_duration_conversion(raw_time: str, expected: str | None) -> None:
    rec = _make_recipe(info={"Prep time": raw_time})
    doc = recipe_to_json(rec)
    if expected is None:
        assert "prepTime" not in doc
    else:
        assert doc["prepTime"] == expected


def test_author_omitted_for_family_and_friend() -> None:
    for stype in ("Family", "Friend"):
        rec = _make_recipe(info={"Source type": stype, "Creator": "Grandma Ostrander"})
        assert "author" not in recipe_to_json(rec)

    rec_web = _make_recipe(info={"Source type": "Website", "Creator": "Orchard Blog"})
    assert recipe_to_json(rec_web)["author"] == {
        "@type": "Person",
        "name": "Orchard Blog",
    }


def test_roundtrip_flat_and_grouped_at_zero_and_with_lead() -> None:
    cases = [
        _make_recipe("flat-soup", "Flat Soup"),
        _make_recipe(
            "lead-tart",
            "Lead Tart",
            ingredients=[
                Ingredient("1", "pinch", "salt", None),
                Ingredient("2", "cups", "flour", "cold"),
                Ingredient("3", "cups", "pears", "sliced"),
            ],
            ingredient_groups={1: "Crust", 2: "Filling"},
            instructions=["Heat oven.", "Mix crust.", "Bake filling."],
            instruction_groups={1: "Crust", 2: "Bake"},
        ),
        _make_recipe(
            "zero-group",
            "Zero Group",
            ingredients=[
                Ingredient("1", "cup", "milk", None),
                Ingredient("2", "tbsp", "cocoa", None),
            ],
            ingredient_groups={0: "Base", 1: "Flavor"},
            instructions=["Warm milk.", "Whisk cocoa."],
            instruction_groups={0: "Step A", 1: "Step B"},
        ),
    ]
    for rec in cases:
        roundtripped = recipe_from_json(json.loads(json.dumps(recipe_to_json(rec))))
        assert render_markdown(roundtripped) == render_markdown(rec)


def test_recipe_from_json_rejects_invalid_shapes() -> None:
    base = recipe_to_json(_make_recipe())

    def _clone() -> dict:
        return json.loads(json.dumps(base))

    with pytest.raises(ValueError):
        recipe_from_json("not a dict")

    bad_type = _clone()
    bad_type["@type"] = "Article"
    with pytest.raises(ValueError):
        recipe_from_json(bad_type)

    no_ext = _clone()
    del no_ext[EXTENSION_KEY]
    with pytest.raises(ValueError):
        recipe_from_json(no_ext)

    for bad_ver in (2, 0, "1", True, None):
        d = _clone()
        d[EXTENSION_KEY]["version"] = bad_ver
        with pytest.raises(ValueError):
            recipe_from_json(d)

    for bad_id in ("Bad_ID", "", "a" * 81, "../evil"):
        d = _clone()
        d["identifier"] = bad_id
        with pytest.raises(ValueError):
            recipe_from_json(d)

    # Non-string in name / info / ingredient
    d = _clone()
    d["name"] = 123
    with pytest.raises(ValueError):
        recipe_from_json(d)

    d = _clone()
    d[EXTENSION_KEY]["info"]["Category"] = ["Dinner"]
    with pytest.raises(ValueError):
        recipe_from_json(d)

    d = _clone()
    d[EXTENSION_KEY]["ingredients"][0]["amount"] = 2
    with pytest.raises(ValueError):
        recipe_from_json(d)

    # MAX_TEXT exceeded
    d = _clone()
    d[EXTENSION_KEY]["notes"] = "x" * (MAX_TEXT + 1)
    with pytest.raises(ValueError):
        recipe_from_json(d)

    # MAX_ITEMS exceeded
    d = _clone()
    d[EXTENSION_KEY]["ingredients"] = [
        {"amount": "1", "unit": None, "name": f"item {i}", "preparation": None}
        for i in range(MAX_ITEMS + 1)
    ]
    with pytest.raises(ValueError):
        recipe_from_json(d)

    # HowToStep after HowToSection
    d = _clone()
    d["recipeInstructions"] = [
        {
            "@type": "HowToSection",
            "name": "Part 1",
            "itemListElement": [{"@type": "HowToStep", "text": "Do A."}],
        },
        {"@type": "HowToStep", "text": "Stray step."},
    ]
    with pytest.raises(ValueError):
        recipe_from_json(d)

    # Empty section
    d = _clone()
    d["recipeInstructions"] = [
        {"@type": "HowToSection", "name": "Empty", "itemListElement": []}
    ]
    with pytest.raises(ValueError):
        recipe_from_json(d)

    # Bad ingredient group start
    for bad_start in (-1, 99, True, "0"):
        d = _clone()
        d[EXTENSION_KEY]["ingredientGroups"] = [{"start": bad_start, "label": "G"}]
        with pytest.raises(ValueError):
            recipe_from_json(d)

    # Validation failures caught via validate_markdown / render_markdown
    d = _clone()
    d[EXTENSION_KEY]["info"]["Status"] = "Bogus"
    with pytest.raises(ValueError):
        recipe_from_json(d)

    d = _clone()
    d[EXTENSION_KEY]["info"]["Unknown Field"] = "nope"
    with pytest.raises(ValueError):
        recipe_from_json(d)

    d = _clone()
    d[EXTENSION_KEY]["story"] = "# Heading inside story"
    with pytest.raises(ValueError):
        recipe_from_json(d)

    # Recipe ID inside ext.info is ignored; identifier wins
    d = _clone()
    d[EXTENSION_KEY]["info"]["Recipe ID"] = "ignored-other-id"
    rec = recipe_from_json(d)
    assert rec.recipe_id == "maple-oat-bars"
    assert rec.info["Recipe ID"] == "maple-oat-bars"


# ---------------------------------------------------------------------------
# public_copy, public_id, prompts helpers
# ---------------------------------------------------------------------------


def test_public_id_and_public_copy_redaction_and_immutability() -> None:
    assert (
        public_id("grandma-ostranders-pot-roast", ["Ostrander"])
        == "grandma-pot-roast"
    )
    assert public_id("juniper-lentil-soup", ["Juniper"]) == "lentil-soup"
    assert public_id("ostrander", ["Ostrander"]) == "recipe"

    fam = _make_recipe(
        "grandma-ostranders-pot-roast",
        "Grandma Ostrander's Pot Roast",
        info={
            "Source type": "Family",
            "Source": "Ostrander binder p. 12",
            "Creator": "Grandma Ostrander",
            "Family": "Ostrander",
            "Friend of": "Hollis",
            "Shared by": "Tessa Vance",
            "Import review": "Needs review",
            "Category": "Dinner",
            "Cookbooks": "Ostrander Classics",
            "Variant of": "ostranders-base-roast",
        },
        story="Made every Sunday by Tessa Vance for the Ostrander clan.",
        picture="images/roast.jpg",
        ingredients=[
            Ingredient("1", "pinch", "Ostrander rub", "mixed by Hollis"),
        ],
        ingredient_groups={0: "Ostrander Seasoning"},
        instructions=["Rub meat with Tessa's favorite seasoning."],
        instruction_groups={0: "Grandma Ostrander's Steps"},
        notes="Ask Hollis for extra herbs.",
        source_note="From the Ostrander family binder.",
    )
    before_md = render_markdown(fam)
    pub = public_copy(fam, private_names=["Maren"])
    assert render_markdown(fam) == before_md  # input untouched

    assert pub.recipe_id == "grandma-pot-roast"
    assert pub.info["Recipe ID"] == "grandma-pot-roast"
    assert pub.info["Source type"] == "Family"
    assert pub.info["Variant of"] == "base-roast"
    assert pub.picture is None
    for dropped in ("Family", "Friend of", "Shared by", "Import review", "Creator", "Source"):
        assert dropped not in pub.info

    pub_md = render_markdown(pub)
    for secret in ("Ostrander", "Tessa", "Vance", "Hollis", "p. 12"):
        assert secret.casefold() not in pub_md.casefold()
    assert "[name]" in pub_md

    # Video recipe keeps Creator and Source in public_copy
    vid = _make_recipe(
        "marcus-crispy-tofu",
        "Crispy Tofu",
        info={
            "Source type": "Video",
            "Creator": "Chef Marco",
            "Source": "https://example.com/tofu",
            "Shared by": "Tessa Vance",
        },
    )
    pub_vid = public_copy(vid)
    assert pub_vid.info["Creator"] == "Chef Marco"
    assert pub_vid.info["Source"] == "https://example.com/tofu"
    assert "Shared by" not in pub_vid.info

    # Public helpers on prompts.py
    terms_with_creator = redaction_terms(vid, [], include_creator=True)
    terms_without_creator = redaction_terms(vid, [], include_creator=False)
    assert "Marco" in terms_with_creator
    assert "Marco" not in terms_without_creator
    pat = redaction_pattern(terms_without_creator)
    assert pat is not None
    assert pat.sub("[name]", "Shared by Tessa Vance") == "Shared by [name]"


# ---------------------------------------------------------------------------
# export_zip and read_zip
# ---------------------------------------------------------------------------


def test_export_zip_private_and_public_collisions_and_variants() -> None:
    r1 = _make_recipe(
        "ostranders-lentil-soup",
        "Ostrander's Lentil Soup",
        info={"Source type": "Family", "Family": "Ostrander"},
    )
    r2 = _make_recipe(
        "juniper-lentil-soup",
        "Juniper Lentil Soup",
        info={"Source type": "Friend", "Friend of": "Juniper"},
    )
    r3 = _make_recipe(
        "ostranders-lentil-soup-instant-pot",
        "Ostrander's Lentil Soup — Instant Pot",
        info={
            "Source type": "Family",
            "Family": "Ostrander",
            "Variant of": "ostranders-lentil-soup",
            "Variant": "Instant Pot",
        },
    )
    # Duplicate id ignored (later one dropped)
    r1_dup = _make_recipe("ostranders-lentil-soup", "Duplicate Ignored")

    priv_bytes = export_zip([r1, r2, r1_dup], public=False, today="2026-12-05")
    with zipfile.ZipFile(io.BytesIO(priv_bytes), "r") as zf:
        names = zf.namelist()
        assert names == [
            "manifest.json",
            "recipes/juniper-lentil-soup.json",
            "recipes/ostranders-lentil-soup.json",
        ]
        for info in zf.infolist():
            assert info.compress_type == zipfile.ZIP_DEFLATED
        manifest = json.loads(zf.read("manifest.json"))
        assert manifest == {
            "format": FORMAT_NAME,
            "version": FORMAT_VERSION,
            "public": False,
            "exported": "2026-12-05",
            "count": 2,
            "recipes": ["juniper-lentil-soup", "ostranders-lentil-soup"],
        }
        r1_doc = json.loads(zf.read("recipes/ostranders-lentil-soup.json"))
        assert r1_doc["name"] == "Ostrander's Lentil Soup"

    pub_bytes = export_zip([r1, r2, r3], public=True, today="2026-12-05")
    with zipfile.ZipFile(io.BytesIO(pub_bytes), "r") as zf:
        manifest = json.loads(zf.read("manifest.json"))
        assert manifest["public"] is True
        assert set(manifest["recipes"]) == {
            "lentil-soup",
            "lentil-soup-2",
            "lentil-soup-instant-pot",
        }
        variant_doc = json.loads(zf.read("recipes/lentil-soup-instant-pot.json"))
        assert variant_doc[EXTENSION_KEY]["info"]["Variant of"] == "lentil-soup"
        # No private term anywhere in the archive
        for entry_name in zf.namelist():
            assert "ostrander" not in entry_name.casefold()
            assert "juniper" not in entry_name.casefold()
            text = zf.read(entry_name).decode("utf-8")
            assert "ostrander" not in text.casefold()
            assert "juniper" not in text.casefold()


def test_read_zip_hostile_inputs_refused() -> None:
    good_rec = recipe_to_json(_make_recipe("oat-bars", "Oat Bars"))
    good_rec_bytes = json.dumps(good_rec).encode("utf-8")

    # Exceeds max_zip_bytes
    good_zip = export_zip([_make_recipe("oat-bars", "Oat Bars")])
    with pytest.raises(ShareError):
        read_zip(good_zip, limits=ShareLimits(max_zip_bytes=10))

    # Not a zip
    with pytest.raises(ShareError):
        read_zip(b"not a zip at all")

    # Too many entries
    with pytest.raises(ShareError):
        read_zip(good_zip, limits=ShareLimits(max_entries=1))

    # Duplicate entry names
    dup_buf = io.BytesIO()
    with zipfile.ZipFile(dup_buf, "w") as zf:
        zf.writestr("manifest.json", _valid_manifest(["oat-bars"]))
        zf.writestr("recipes/oat-bars.json", good_rec_bytes)
        zf.writestr("recipes/oat-bars.json", good_rec_bytes)
    with pytest.raises(ShareError, match="duplicate"):
        read_zip(dup_buf.getvalue())

    # Unsafe entry names
    for bad_name in (
        "",
        "/etc/passwd",
        "recipes\\oat-bars.json",
        "C:oat-bars.json",
        "../escape.json",
        "recipes/../oat-bars.json",
        "./manifest.json",
        "recipes//oat-bars.json",
    ):
        raw = _zip_from_entries(
            [
                ("manifest.json", _valid_manifest(["oat-bars"])),
                ("recipes/oat-bars.json", good_rec_bytes),
                (bad_name, b"x"),
            ]
        )
        with pytest.raises(ShareError):
            read_zip(raw)

    # NUL byte in entry name (patched in raw bytes because ZipInfo truncates at NUL on write)
    nul_raw = _zip_from_entries(
        [
            ("manifest.json", _valid_manifest(["oat-bars"])),
            ("recipes/oat-bars.json", good_rec_bytes),
            ("recipes/nulXbyte.txt", b"x"),
        ]
    ).replace(b"nulXbyte", b"nul\x00byte")
    with pytest.raises(ShareError, match="NUL"):
        read_zip(nul_raw)

    # Encrypted entry
    enc_raw = bytearray(good_zip)
    # Set general purpose bit flag 0x1 on first local header and central directory entry
    lh_pos = enc_raw.find(b"PK\x03\x04")
    cd_pos = enc_raw.find(b"PK\x01\x02")
    assert lh_pos != -1 and cd_pos != -1
    enc_raw[lh_pos + 6] |= 0x01
    enc_raw[cd_pos + 8] |= 0x01
    with pytest.raises(ShareError, match="encrypted"):
        read_zip(bytes(enc_raw))

    # Unsupported compression (BZIP2)
    bzip_zip = _zip_from_entries(
        [
            ("manifest.json", _valid_manifest(["oat-bars"])),
            ("recipes/oat-bars.json", good_rec_bytes),
        ],
        compression=zipfile.ZIP_BZIP2,
    )
    with pytest.raises(ShareError, match="compression"):
        read_zip(bzip_zip)

    # Declared entry size too big (even on ignored file)
    big_ignored = _zip_from_entries(
        [
            ("manifest.json", _valid_manifest(["oat-bars"])),
            ("recipes/oat-bars.json", good_rec_bytes),
            ("extra.txt", b"a" * 5000),
        ]
    )
    with pytest.raises(ShareError):
        read_zip(big_ignored, limits=ShareLimits(max_entry_bytes=2000))

    # Declared total size too big
    with pytest.raises(ShareError):
        read_zip(big_ignored, limits=ShareLimits(max_entry_bytes=10000, max_total_bytes=4000))

    # Lying header (zip bomb): patch declared file_size in central directory and local header to 10
    bomb_payload = b"A" * 50_000
    bomb_zip = bytearray(
        _zip_from_entries(
            [
                ("manifest.json", _valid_manifest(["oat-bars"])),
                ("recipes/oat-bars.json", good_rec_bytes),
                ("bomb.txt", bomb_payload),
            ]
        )
    )
    # Patch file_size (uncompressed size) for bomb.txt in local header and central directory
    lh_bomb = bomb_zip.find(b"bomb.txt")
    # Local file header starts 30 bytes before filename; uncompressed size is at offset +22..+26
    lh_start = lh_bomb - 30
    assert bomb_zip[lh_start : lh_start + 4] == b"PK\x03\x04"
    struct.pack_into("<I", bomb_zip, lh_start + 22, 10)
    cd_bomb = bomb_zip.find(b"bomb.txt", lh_bomb + 1)
    cd_start = cd_bomb - 46
    assert bomb_zip[cd_start : cd_start + 4] == b"PK\x01\x02"
    struct.pack_into("<I", bomb_zip, cd_start + 24, 10)
    with pytest.raises(ShareError):
        read_zip(bytes(bomb_zip), limits=ShareLimits(max_entry_bytes=5000, max_total_bytes=20_000))

    # Missing manifest.json
    no_manifest = _zip_from_entries([("recipes/oat-bars.json", good_rec_bytes)])
    with pytest.raises(ShareError, match="manifest"):
        read_zip(no_manifest)

    # Higher version says newer recipeinator
    newer = _zip_from_entries(
        [
            (
                "manifest.json",
                json.dumps({"format": FORMAT_NAME, "version": 99, "public": False}).encode(),
            ),
            ("recipes/oat-bars.json", good_rec_bytes),
        ]
    )
    with pytest.raises(ShareError, match="newer"):
        read_zip(newer)

    # Wrong format / bool version / no recipes
    for bad_manifest in (
        b"not json",
        b"[]",
        json.dumps({"format": "other", "version": 1}).encode(),
        json.dumps({"format": FORMAT_NAME, "version": True}).encode(),
    ):
        raw = _zip_from_entries(
            [("manifest.json", bad_manifest), ("recipes/oat-bars.json", good_rec_bytes)]
        )
        with pytest.raises(ShareError):
            read_zip(raw)

    no_recipes = _zip_from_entries([("manifest.json", _valid_manifest([]))])
    with pytest.raises(ShareError, match="no recipe"):
        read_zip(no_recipes)


def test_read_zip_per_item_problems_and_ignored_entries() -> None:
    good_rec = recipe_to_json(_make_recipe("good-bars", "Good Bars"))
    mismatch_rec = recipe_to_json(_make_recipe("wrong-id", "Wrong ID"))

    raw = _zip_from_entries(
        [
            ("manifest.json", _valid_manifest(["good-bars"])),
            ("recipes/", b""),
            ("README.txt", b"ignored"),
            ("recipes/sub/nested.json", b"{}"),
            ("recipes/good-bars.json", json.dumps(good_rec).encode("utf-8")),
            ("recipes/bad-utf8.json", b"\xff\xfe"),
            ("recipes/bad-json.json", b"{broken"),
            ("recipes/mismatch.json", json.dumps(mismatch_rec).encode("utf-8")),
            ("recipes/invalid-schema.json", json.dumps({"@type": "Thing"}).encode("utf-8")),
        ]
    )
    bundle = read_zip(raw)
    assert bundle.public is False
    assert bundle.ignored == ("recipes/", "README.txt", "recipes/sub/nested.json")
    assert len(bundle.items) == 5

    by_entry = {item.entry: item for item in bundle.items}
    assert by_entry["recipes/good-bars.json"].problem is None
    assert by_entry["recipes/good-bars.json"].markdown is not None
    assert by_entry["recipes/bad-utf8.json"].markdown is None
    assert by_entry["recipes/bad-utf8.json"].problem is not None
    assert by_entry["recipes/bad-json.json"].markdown is None
    assert by_entry["recipes/mismatch.json"].markdown is None
    assert "mismatch" in (by_entry["recipes/mismatch.json"].problem or "")
    assert by_entry["recipes/invalid-schema.json"].markdown is None


# ---------------------------------------------------------------------------
# apply_import
# ---------------------------------------------------------------------------


def test_apply_import_add_skip_replace_keep_and_variant_rewrite(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "recipes.db"
    with open_store(db_path) as st:
        existing_skip = _make_recipe("skip-me", "Original Skip")
        existing_replace = _make_recipe("replace-me", "Original Replace")
        existing_keep = _make_recipe("keep-me", "Original Keep")
        for rec in (existing_skip, existing_replace, existing_keep):
            assert st.add_markdown(render_markdown(rec)) == []
        skip_md_before = st.get_markdown("skip-me")

        # Mark replace-me as edited_in_app=0 to verify replace marks edited_in_app=1
        st._conn.execute(
            "UPDATE recipes SET edited_in_app = 0 WHERE recipe_id = 'replace-me'"
        )

        # Build bundle with variant appearing BEFORE original to test pre-pass rewrite
        zip_bytes = export_zip(
            [
                _make_recipe("brand-new", "Brand New"),
                _make_recipe("skip-me", "Updated Skip"),
                _make_recipe("replace-me", "Updated Replace"),
                _make_recipe(
                    "a-variant",
                    "Keep Variant",
                    info={"Variant of": "keep-me", "Variant": "Instant Pot"},
                ),
                _make_recipe("keep-me", "Imported Keep"),
            ]
        )
        bundle = read_zip(zip_bytes)
        # Add one failed item manually to test failed reporting
        bundle_with_bad = ImportBundle(
            public=bundle.public,
            items=bundle.items
            + (
                ImportItem(
                    entry="recipes/broken.json",
                    recipe_id=None,
                    title=None,
                    markdown=None,
                    problem="bad json",
                ),
            ),
            ignored=bundle.ignored,
        )

        # Invalid choice raises ValueError before writing anything
        with pytest.raises(ValueError):
            apply_import(st, bundle_with_bad, {"skip-me": "destroy"})
        assert st.get("brand-new") is None

        with pytest.raises(ValueError):
            apply_import(st, bundle_with_bad, {}, default="destroy")
        assert st.get("brand-new") is None

        res = apply_import(
            st,
            bundle_with_bad,
            {"skip-me": "skip", "replace-me": "replace", "keep-me": "keep"},
        )
        assert set(res.added) == {"brand-new", "a-variant"}
        assert res.replaced == ["replace-me"]
        assert res.kept_both == [("keep-me", "keep-me-2")]
        assert "keep-me-2" not in res.added
        assert res.skipped == ["skip-me"]
        assert res.failed == [("recipes/broken.json", "bad json")]

        assert st.get_markdown("skip-me") == skip_md_before
        replaced_rec = st.get("replace-me")
        assert replaced_rec is not None and replaced_rec.title == "Updated Replace"
        rows_by_id = {r.recipe_id: r for r in st.list_recipes()}
        assert rows_by_id["replace-me"].edited_in_app is True

        kept_orig = st.get("keep-me")
        kept_copy = st.get("keep-me-2")
        assert kept_orig is not None and kept_orig.title == "Original Keep"
        assert kept_copy is not None and kept_copy.title == "Imported Keep"

        variant_rec = st.get("a-variant")
        assert variant_rec is not None
        assert variant_rec.info.get("Variant of") == "keep-me-2"
