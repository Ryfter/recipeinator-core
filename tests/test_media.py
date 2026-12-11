"""Tests for recipe pictures, story editing, lossless metadata stripping, share zips, and web routes."""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import struct
import subprocess
import sys
import zipfile
import zlib

from fastapi.testclient import TestClient
import pytest

from recipeinator.cli import main as cli_main
from recipeinator.format import parse_markdown, render_markdown
from recipeinator.media import (
    MAX_IMAGE_BYTES,
    MAX_IMAGE_PIXELS,
    MAX_PICTURES,
    MEDIA_ENV,
    MEDIA_TYPES,
    PICTURE_PATH_RE,
    MediaError,
    MediaStore,
    clean_image,
    default_media_dir,
    is_managed_path,
    sniff_image_type,
    strip_metadata,
)
from recipeinator.model import Ingredient, Recipe, recipe_pictures
from recipeinator.scale import scale_recipe
from recipeinator.share import (
    DEFAULT_LIMITS,
    EXTENSION_KEY,
    FORMAT_NAME,
    FORMAT_VERSION,
    ShareError,
    ShareLimits,
    apply_import,
    export_zip,
    public_copy,
    read_zip,
    recipe_to_json,
)
from recipeinator.store import MAX_STORY_CHARS, SCHEMA_VERSION, open_store
from recipeinator.web import create_app


# ---------------------------------------------------------------------------
# Pure-stdlib synthetic JPEG / PNG / WebP builders (no Pillow required)
# ---------------------------------------------------------------------------


def _jpeg_segment(marker: int, payload: bytes) -> bytes:
    return b"\xff" + bytes([marker]) + struct.pack(">H", len(payload) + 2) + payload


def _build_exif_tiff(
    *,
    endian: str = "<",
    orientation: int | None = None,
    include_gps: bool = False,
    camera_make: bytes | None = None,
) -> bytes:
    """Build a valid EXIF TIFF payload (without the 'Exif\\0\\0' prefix)."""
    entries: list[tuple[int, int, int, bytes]] = []
    extra_blobs: list[bytes] = []
    if camera_make is not None:
        make_bytes = camera_make + b"\x00"
        if len(make_bytes) <= 4:
            val_field = make_bytes.ljust(4, b"\x00")
            entries.append((0x010F, 2, len(make_bytes), val_field))
        else:
            entries.append((0x010F, 2, len(make_bytes), b"PTR!"))
            extra_blobs.append(make_bytes)
    if orientation is not None:
        val_field = struct.pack(endian + "HH", orientation, 0)
        entries.append((0x0112, 3, 1, val_field))
    if include_gps:
        # GPSInfo IFD pointer (0x8825) + dummy GPS marker bytes
        gps_payload = b"GPS-LAT-40.7128-LON-74.0060\x00"
        entries.append((0x8825, 4, 1, b"PTR!"))
        extra_blobs.append(gps_payload)

    header = (b"II" if endian == "<" else b"MM") + struct.pack(endian + "HI", 42, 8)
    ifd_size = 2 + len(entries) * 12 + 4
    next_offset = 8 + ifd_size

    out_entries: list[bytes] = []
    blob_idx = 0
    for tag, typ, count, val_field in entries:
        if val_field == b"PTR!":
            blob = extra_blobs[blob_idx]
            blob_idx += 1
            val_field = struct.pack(endian + "I", next_offset)
            next_offset += len(blob)
        out_entries.append(struct.pack(endian + "HHI", tag, typ, count) + val_field)

    return (
        header
        + struct.pack(endian + "H", len(entries))
        + b"".join(out_entries)
        + struct.pack(endian + "I", 0)
        + b"".join(extra_blobs)
    )


def _make_jpeg(
    width: int = 8,
    height: int = 6,
    *,
    include_app0: bool = True,
    extra_pre_segments: list[bytes] = (),
    extra_post_segments: list[bytes] = (),
    entropy: bytes = b"\x01\x02\xff\x00\x03\xff\xd0\x04",
    trailing: bytes = b"",
    progressive: bool = False,
) -> bytes:
    parts: list[bytes] = [b"\xff\xd8"]
    if include_app0:
        parts.append(_jpeg_segment(0xE0, b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"))
    parts.extend(extra_pre_segments)
    # Minimal DQT
    parts.append(_jpeg_segment(0xDB, b"\x00" + bytes(range(1, 65))))
    # SOF0 (baseline) or SOF2 (progressive)
    sof_marker = 0xC2 if progressive else 0xC0
    sof_payload = struct.pack(">BHHB", 8, height, width, 1) + b"\x01\x11\x00"
    parts.append(_jpeg_segment(sof_marker, sof_payload))
    # Minimal DHT
    parts.append(_jpeg_segment(0xC4, b"\x00" + b"\x00" * 16))
    # SOS + entropy
    sos_payload = b"\x01\x01\x00\x00\x3f\x00"
    parts.append(_jpeg_segment(0xDA, sos_payload))
    parts.append(entropy)
    if progressive:
        parts.append(_jpeg_segment(0xC4, b"\x10" + b"\x00" * 16))
        parts.append(_jpeg_segment(0xDA, sos_payload))
        parts.append(b"\x05\x06\xff\x00\x07")
    parts.extend(extra_post_segments)
    parts.append(b"\xff\xd9")
    parts.append(trailing)
    return b"".join(parts)


def _png_chunk(ctype: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(ctype + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + ctype + data + struct.pack(">I", crc)


def _make_png(
    width: int = 4,
    height: int = 3,
    *,
    extra_chunks: list[tuple[bytes, bytes]] = (),
    trailing: bytes = b"",
) -> bytes:
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    # 1x1-style tiny valid deflate block for IDAT
    raw_scanlines = b"".join(b"\x00" + b"\x80\x40\x20" * min(width, 4) for _ in range(min(height, 4)))
    idat = zlib.compress(raw_scanlines)
    chunks = [b"\x89PNG\r\n\x1a\n", _png_chunk(b"IHDR", ihdr)]
    for ctype, cdata in extra_chunks:
        chunks.append(_png_chunk(ctype, cdata))
    chunks.append(_png_chunk(b"IDAT", idat))
    chunks.append(_png_chunk(b"IEND", b""))
    chunks.append(trailing)
    return b"".join(chunks)


def _webp_chunk(fourcc: bytes, payload: bytes) -> bytes:
    pad = b"\x00" if (len(payload) & 1) else b""
    return fourcc + struct.pack("<I", len(payload)) + payload + pad


def _make_webp_vp8(
    width: int = 16,
    height: int = 12,
    *,
    vp8x_flags: int | None = None,
    extra_chunks: list[tuple[bytes, bytes]] = (),
    trailing: bytes = b"",
) -> bytes:
    chunks: list[bytes] = []
    if vp8x_flags is not None:
        w1 = width - 1
        h1 = height - 1
        vp8x = bytes(
            [
                vp8x_flags,
                0,
                0,
                0,
                w1 & 0xFF,
                (w1 >> 8) & 0xFF,
                (w1 >> 16) & 0xFF,
                h1 & 0xFF,
                (h1 >> 8) & 0xFF,
                (h1 >> 16) & 0xFF,
            ]
        )
        chunks.append(_webp_chunk(b"VP8X", vp8x))
    vp8_payload = b"\x10\x00\x00\x9d\x01\x2a" + struct.pack("<HH", width, height) + b"\x00\x00"
    chunks.append(_webp_chunk(b"VP8 ", vp8_payload))
    for fourcc, cdata in extra_chunks:
        chunks.append(_webp_chunk(fourcc, cdata))
    body = b"WEBP" + b"".join(chunks)
    return b"RIFF" + struct.pack("<I", len(body)) + body + trailing


def _make_webp_vp8l(width: int = 20, height: int = 15, *, trailing: bytes = b"") -> bytes:
    bits = ((width - 1) & 0x3FFF) | (((height - 1) & 0x3FFF) << 14)
    payload = b"\x2f" + struct.pack("<I", bits) + b"\x00\x00\x00"
    body = b"WEBP" + _webp_chunk(b"VP8L", payload)
    return b"RIFF" + struct.pack("<I", len(body)) + body + trailing


def _make_recipe(
    recipe_id: str = "sunday-buns",
    title: str = "Sunday Buns",
    *,
    info: dict[str, str] | None = None,
    story: str | None = None,
    picture: str | None = None,
    extra_pictures: list[str] | None = None,
) -> Recipe:
    full_info: dict[str, str] = {"Recipe ID": recipe_id}
    if info:
        full_info.update(info)
    return Recipe(
        title=title,
        recipe_id=recipe_id,
        info=full_info,
        ingredients=[Ingredient("2", "cups", "flour", None)],
        instructions=["Mix dough and bake until golden."],
        story=story,
        picture=picture,
        extra_pictures=list(extra_pictures) if extra_pictures else [],
    )


# ---------------------------------------------------------------------------
# Module isolation (no web stack, no PIL, no store in media.py)
# ---------------------------------------------------------------------------


def test_media_imports_without_web_pil_or_store() -> None:
    code = """
import sys
for mod in ("fastapi", "starlette", "uvicorn", "jinja2", "PIL", "recipeinator.store"):
    sys.modules[mod] = None
import recipeinator.media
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


# ---------------------------------------------------------------------------
# Model, scale, and Markdown format
# ---------------------------------------------------------------------------


def test_model_extra_pictures_and_scale_copy() -> None:
    from dataclasses import fields
    from fractions import Fraction

    recipe_fields = [f.name for f in fields(Recipe)]
    assert recipe_fields[-1] == "extra_pictures"

    rec = _make_recipe(
        picture="  pictures/sunday-buns/0123456789abcdef.jpg  ",
        extra_pictures=["  ", "pictures/sunday-buns/fedcba9876543210.png ", ""],
    )
    assert recipe_pictures(rec) == [
        "pictures/sunday-buns/0123456789abcdef.jpg",
        "pictures/sunday-buns/fedcba9876543210.png",
    ]

    scaled = scale_recipe(rec, Fraction(2)).recipe
    assert scaled.picture == rec.picture
    assert scaled.extra_pictures == rec.extra_pictures
    scaled.extra_pictures.append("mutated")
    assert "mutated" not in rec.extra_pictures

    pub = public_copy(rec)
    assert pub.picture is None
    assert pub.extra_pictures == []


def test_format_multiple_pictures_roundtrip_and_errors() -> None:
    p1 = "pictures/sunday-buns/0123456789abcdef.jpg"
    p2 = "pictures/sunday-buns/fedcba9876543210.png"
    rec = _make_recipe(picture=p1, extra_pictures=[p2])
    md = render_markdown(rec)
    assert f"## Picture\n\n![lead image]({p1})\n![picture]({p2})\n\n## Ingredient List" in md
    assert parse_markdown(md) == rec

    # Blank lines inside ## Picture are tolerated and normalized away on render
    with_blanks = md.replace(f"![lead image]({p1})\n![picture]({p2})", f"![lead image]({p1})\n\n![picture]({p2})")
    assert parse_markdown(with_blanks) == rec
    assert render_markdown(parse_markdown(with_blanks)) == md

    # Legacy unmanaged paths remain legal Markdown
    legacy = _make_recipe(picture="images/a.jpg", extra_pictures=["images/b.png"])
    assert parse_markdown(render_markdown(legacy)) == legacy

    # Render errors
    with pytest.raises(ValueError):
        render_markdown(_make_recipe(picture=None, extra_pictures=[p2]))
    with pytest.raises(ValueError):
        render_markdown(_make_recipe(picture=p1, extra_pictures=["   "]))
    with pytest.raises(ValueError):
        render_markdown(_make_recipe(picture=p1, extra_pictures=["a\nb.jpg"]))
    with pytest.raises(ValueError):
        render_markdown(_make_recipe(picture=p1, extra_pictures=[p1]))
    with pytest.raises(ValueError):
        render_markdown(_make_recipe(picture=p1, extra_pictures=[p2, p2]))

    # Parse errors: second lead line, bad line, duplicate path (all include line number)
    second_lead = md.replace(f"![picture]({p2})", f"![lead image]({p2})")
    with pytest.raises(ValueError, match=r"line \d+: unexpected extra content in Picture section"):
        parse_markdown(second_lead)

    dup_line = md.replace(f"![picture]({p2})", f"![picture]({p1})")
    with pytest.raises(ValueError, match=r"line \d+"):
        parse_markdown(dup_line)


# ---------------------------------------------------------------------------
# media.py: sniffing, stripping, orientation, limits, MediaStore
# ---------------------------------------------------------------------------


def test_default_media_dir_and_sniffing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(MEDIA_ENV, raising=False)
    assert default_media_dir(":memory:") is None
    assert default_media_dir(tmp_path / "recipes.db") == tmp_path / "recipes-media"

    custom = tmp_path / "custom-media"
    monkeypatch.setenv(MEDIA_ENV, str(custom))
    assert default_media_dir(":memory:") == custom
    assert default_media_dir(tmp_path / "recipes.db") == custom

    assert sniff_image_type(_make_jpeg()) == "jpeg"
    assert sniff_image_type(_make_png()) == "png"
    assert sniff_image_type(_make_webp_vp8()) == "webp"

    for bad in (
        b"",
        b"<svg xmlns='http://www.w3.org/2000/svg'></svg>",
        b"GIF89a\x01\x00\x01\x00",
        b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00",
        b"BM\x36\x00\x00\x00",
        b"II*\x00\x08\x00\x00\x00",
        b"<html><body>hi</body></html>",
    ):
        assert sniff_image_type(bad) is None
        with pytest.raises(MediaError, match="not a supported picture"):
            clean_image(bad)


def test_jpeg_stripping_orientation_icc_progressive_and_idempotency() -> None:
    # Clean JPEG without metadata is byte-identical
    plain = _make_jpeg()
    cleaned_plain, ext = clean_image(plain)
    assert ext == "jpg"
    assert cleaned_plain == plain
    assert clean_image(cleaned_plain) == (cleaned_plain, "jpg")

    # JPEG with EXIF (GPS + camera + Orientation=6), XMP, ICC profile, non-ICC APP2, APP14, COM, trailing
    for endian in ("<", ">"):
        exif = _build_exif_tiff(
            endian=endian, orientation=6, include_gps=True, camera_make=b"SecretCam"
        )
        icc = _jpeg_segment(0xE2, b"ICC_PROFILE\x00\x01\x01dummy-icc")
        mpf = _jpeg_segment(0xE2, b"MPF\x00should-drop")
        adobe = _jpeg_segment(0xEE, b"Adobe\x00\x64\x00\x00\x00\x00\x01")
        xmp = _jpeg_segment(0xE1, b"http://ns.adobe.com/xap/1.0/\x00<x:xmpmeta>SECRET_XMP</x:xmpmeta>")
        dirty = _make_jpeg(
            extra_pre_segments=[
                xmp,
                _jpeg_segment(0xE1, b"Exif\x00\x00" + exif),
                icc,
                mpf,
                adobe,
                _jpeg_segment(0xED, b"Photoshop 3.0 IPTC_SECRET"),
                _jpeg_segment(0xFE, b"COMMENT_SECRET"),
            ],
            extra_post_segments=[_jpeg_segment(0xFE, b"POST_SOS_SECRET")],
            trailing=b"TRAILING_GARBAGE",
            progressive=True,
        )
        cleaned, ext = clean_image(dirty)
        assert ext == "jpg"
        assert b"SecretCam" not in cleaned
        assert b"GPS-LAT" not in cleaned
        assert b"SECRET_XMP" not in cleaned
        assert b"IPTC_SECRET" not in cleaned
        assert b"COMMENT_SECRET" not in cleaned
        assert b"POST_SOS_SECRET" not in cleaned
        assert b"should-drop" not in cleaned
        assert b"TRAILING_GARBAGE" not in cleaned
        assert b"ICC_PROFILE\x00" in cleaned
        assert b"Adobe\x00" in cleaned
        # Minimal EXIF orientation=6 preserved right after APP0
        assert b"Exif\x00\x00II\x2a\x00\x08\x00\x00\x00\x01\x00\x12\x01\x03\x00\x01\x00\x00\x00\x06\x00\x00\x00\x00\x00\x00\x00" in cleaned
        assert cleaned.endswith(b"\xff\xd9")
        # Idempotent
        assert clean_image(cleaned) == (cleaned, "jpg")

    # Orientation == 1 drops EXIF completely
    exif_1 = _build_exif_tiff(orientation=1, include_gps=True)
    j1 = _make_jpeg(extra_pre_segments=[_jpeg_segment(0xE1, b"Exif\x00\x00" + exif_1)])
    c1, _ = clean_image(j1)
    assert b"Exif\x00\x00" not in c1

    # Corrupt EXIF does not fail upload
    j_corrupt_exif = _make_jpeg(extra_pre_segments=[_jpeg_segment(0xE1, b"Exif\x00\x00BADTIFF")])
    c_bad, _ = clean_image(j_corrupt_exif)
    assert b"Exif\x00\x00" not in c_bad

    # No APP0 + orientation=8 places minimal EXIF right after SOI
    exif_8 = _build_exif_tiff(orientation=8)
    j_no_app0 = _make_jpeg(
        include_app0=False,
        extra_pre_segments=[_jpeg_segment(0xE1, b"Exif\x00\x00" + exif_8)],
    )
    c8, _ = clean_image(j_no_app0)
    assert c8[:4] == b"\xff\xd8\xff\xe1"
    assert clean_image(c8) == (c8, "jpg")


def test_png_and_webp_stripping_and_limits() -> None:
    # Clean PNG is byte-identical
    clean_png = _make_png()
    out_png, ext = clean_image(clean_png)
    assert ext == "png"
    assert out_png == clean_png

    # Dirty PNG strips metadata chunks and trailing bytes while keeping colour chunks
    dirty_png = _make_png(
        extra_chunks=[
            (b"sRGB", b"\x00"),
            (b"tEXt", b"Author\x00SecretName"),
            (b"eXIf", b"II*\x00GPS_DATA"),
            (b"tIME", b"\x07\xea\x0c\x05\x00\x00\x00"),
            (b"prVt", b"private-chunk"),
        ],
        trailing=b"EXTRA_AFTER_IEND",
    )
    stripped_png, _ = clean_image(dirty_png)
    assert b"sRGB" in stripped_png
    assert b"SecretName" not in stripped_png
    assert b"GPS_DATA" not in stripped_png
    assert b"private-chunk" not in stripped_png
    assert b"EXTRA_AFTER_IEND" not in stripped_png
    assert clean_image(stripped_png) == (stripped_png, "png")

    # Bad CRC -> MediaError
    bad_crc_png = bytearray(clean_png)
    bad_crc_png[-1] ^= 0xFF
    with pytest.raises(MediaError):
        clean_image(bytes(bad_crc_png))

    # Clean WebP VP8 & VP8L are byte-identical
    clean_vp8 = _make_webp_vp8()
    assert clean_image(clean_vp8) == (clean_vp8, "webp")
    clean_vp8l = _make_webp_vp8l()
    assert clean_image(clean_vp8l) == (clean_vp8l, "webp")

    # Dirty WebP strips EXIF/XMP/unknown, clears VP8X EXIF/XMP bits (0x08|0x04), keeps ICCP (0x20)
    dirty_webp = _make_webp_vp8(
        vp8x_flags=0x20 | 0x08 | 0x04,
        extra_chunks=[
            (b"ICCP", b"icc-bytes"),
            (b"EXIF", b"SECRET_EXIF_ODD"),
            (b"XMP ", b"<xmp>SECRET</xmp>"),
            (b"JUNK", b"drop-me"),
        ],
        trailing=b"AFTER_RIFF",
    )
    stripped_webp, ext = clean_image(dirty_webp)
    assert ext == "webp"
    assert b"SECRET_EXIF" not in stripped_webp
    assert b"SECRET" not in stripped_webp
    assert b"drop-me" not in stripped_webp
    assert b"AFTER_RIFF" not in stripped_webp
    assert b"ICCP" in stripped_webp
    # VP8X flags byte at offset 12 + 8 = 20 should have 0x20 set and 0x08|0x04 cleared
    assert stripped_webp[20] == 0x20
    assert clean_image(stripped_webp) == (stripped_webp, "webp")

    # Size limit
    with pytest.raises(MediaError, match="too large"):
        clean_image(b"\xff\xd8\xff" + b"\x00" * MAX_IMAGE_BYTES)

    # Pixel bomb limits (from header without decoding)
    bomb_jpeg = _make_jpeg(width=10_000, height=10_000)
    assert len(bomb_jpeg) < 1000
    with pytest.raises(MediaError, match="pixel"):
        clean_image(bomb_jpeg)

    bomb_png = _make_png(width=9000, height=9000)
    with pytest.raises(MediaError, match="pixel"):
        clean_image(bomb_png)

    zero_png = _make_png(width=0, height=10)
    with pytest.raises(MediaError, match="pixel"):
        clean_image(zero_png)

    bomb_webp = _make_webp_vp8(width=9000, height=9000, vp8x_flags=0)
    with pytest.raises(MediaError, match="pixel"):
        clean_image(bomb_webp)


def test_media_store_save_dedupe_symlink_and_delete(tmp_path: Path) -> None:
    media_root = tmp_path / "recipes-media"
    ms = MediaStore(media_root)
    assert ms.root == media_root
    assert not media_root.exists()  # nothing created on __init__

    img = _make_png(extra_chunks=[(b"tEXt", b"Comment\x00stripme")])
    rel = ms.save("sunday-buns", img)
    assert is_managed_path(rel, "sunday-buns")
    assert not is_managed_path(rel, "other-recipe")
    assert PICTURE_PATH_RE.fullmatch(rel) is not None

    cleaned, _ = clean_image(img)
    expected_hash = hashlib.sha256(cleaned).hexdigest()[:16]
    assert rel == f"pictures/sunday-buns/{expected_hash}.png"
    assert ms.exists(rel)
    assert ms.read(rel) == cleaned

    # Identical upload dedupes without rewriting
    target = ms.path_for(rel)
    old_inode = target.stat().st_ino
    assert ms.save("sunday-buns", img) == rel
    assert target.stat().st_ino == old_inode

    # Invalid paths rejected
    assert ms.exists("../evil.png") is False
    with pytest.raises(MediaError):
        ms.path_for("pictures/sunday-buns/not-a-hash.png")
    with pytest.raises(MediaError):
        ms.save("../escape", img)

    # Pre-planted symlinked recipe folder must not let save escape
    outside = tmp_path / "outside"
    outside.mkdir()
    symlink_dir = media_root / "pictures" / "evil-link"
    symlink_dir.symlink_to(outside)
    with pytest.raises(MediaError):
        ms.save("evil-link", img)
    assert list(outside.iterdir()) == []

    # Delete removes file and empty recipe directory
    assert ms.delete(rel) is True
    assert ms.delete(rel) is False
    assert not target.parent.exists()
    with pytest.raises(FileNotFoundError):
        ms.read(rel)


# ---------------------------------------------------------------------------
# store.py: set_story, add_picture, remove_picture, set_lead_picture
# ---------------------------------------------------------------------------


def test_store_story_and_picture_methods(tmp_path: Path) -> None:
    assert SCHEMA_VERSION >= 2
    db_path = tmp_path / "recipes.db"
    with open_store(db_path) as st:
        assert st.add_markdown(render_markdown(_make_recipe())) == []

        # Story
        st.set_story("sunday-buns", "  Baked every Sunday.\r\n\r\nWarm with honey.  ")
        rec = st.get("sunday-buns")
        assert rec is not None
        assert rec.story == "Baked every Sunday.\n\nWarm with honey."
        assert len(st.list_recipes(text="Warm with honey")) == 1

        # Clear story removes section
        st.set_story("sunday-buns", "   ")
        assert "## Story" not in st.get_markdown("sunday-buns")

        # Invalid stories
        with pytest.raises(ValueError):
            st.set_story("sunday-buns", "x" * (MAX_STORY_CHARS + 1))
        with pytest.raises(ValueError):
            st.set_story("sunday-buns", "# Spoofed heading")
        with pytest.raises(ValueError):
            st.set_story("sunday-buns", "> **Source note:** fake")
        with pytest.raises(KeyError):
            st.set_story("missing", "hello")

        # Pictures
        p1 = "pictures/sunday-buns/1111111111111111.jpg"
        p2 = "pictures/sunday-buns/2222222222222222.png"
        p3 = "pictures/sunday-buns/3333333333333333.webp"

        with pytest.raises(ValueError):
            st.add_picture("sunday-buns", "images/unmanaged.jpg")
        with pytest.raises(ValueError):
            st.add_picture("sunday-buns", "pictures/other/1111111111111111.jpg")

        st.add_picture("sunday-buns", p1)
        st.add_picture("sunday-buns", p2)
        st.add_picture("sunday-buns", p3)
        assert recipe_pictures(st.get("sunday-buns")) == [p1, p2, p3]  # type: ignore[arg-type]

        # Duplicate add is no-op; lead=True promotes
        st.add_picture("sunday-buns", p2)
        assert recipe_pictures(st.get("sunday-buns")) == [p1, p2, p3]  # type: ignore[arg-type]
        st.set_lead_picture("sunday-buns", p3)
        assert recipe_pictures(st.get("sunday-buns")) == [p3, p1, p2]  # type: ignore[arg-type]

        # Remove lead promotes first extra
        assert st.remove_picture("sunday-buns", p3) is True
        assert recipe_pictures(st.get("sunday-buns")) == [p1, p2]  # type: ignore[arg-type]
        assert st.remove_picture("sunday-buns", p3) is False

        with pytest.raises(ValueError):
            st.set_lead_picture("sunday-buns", p3)

        # MAX_PICTURES cap
        for i in range(2, MAX_PICTURES):
            st.add_picture("sunday-buns", f"pictures/sunday-buns/{i:016x}.jpg")
        with pytest.raises(ValueError):
            st.add_picture("sunday-buns", f"pictures/sunday-buns/{999:016x}.jpg")


# ---------------------------------------------------------------------------
# share.py: export/import zip with pictures
# ---------------------------------------------------------------------------


def test_share_export_and_import_pictures(tmp_path: Path) -> None:
    src_db = tmp_path / "src.db"
    src_media = MediaStore(tmp_path / "src-media")

    jpg1 = _make_jpeg(width=10, height=8)
    png2 = _make_png(width=6, height=6)

    with open_store(src_db) as st:
        fam = _make_recipe(
            "ostranders-sunday-buns",
            "Ostrander's Sunday Buns",
            info={"Source type": "Family", "Family": "Ostrander", "Shared by": "Tessa Vance"},
            story="Baked by Tessa.",
        )
        assert st.add_markdown(render_markdown(fam)) == []
        rel1 = src_media.save("ostranders-sunday-buns", jpg1)
        rel2 = src_media.save("ostranders-sunday-buns", png2)
        st.add_picture("ostranders-sunday-buns", rel1)
        st.add_picture("ostranders-sunday-buns", rel2)
        saved_fam = st.get("ostranders-sunday-buns")
        assert saved_fam is not None

    # recipe_to_json validation
    with pytest.raises(ValueError):
        recipe_to_json(saved_fam, pictures=["pictures/other/1111111111111111.jpg"])

    # Private export includes pictures by default; entry order manifest -> recipes -> pictures
    priv_zip = export_zip([saved_fam], public=False, media=src_media, today="2026-12-05")
    with zipfile.ZipFile(io.BytesIO(priv_zip), "r") as zf:
        names = zf.namelist()
        assert names[0] == "manifest.json"
        assert names[1] == "recipes/ostranders-sunday-buns.json"
        assert names[2:] == [rel1, rel2]
        manifest = json.loads(zf.read("manifest.json"))
        assert manifest == {
            "format": FORMAT_NAME,
            "version": FORMAT_VERSION,
            "public": False,
            "exported": "2026-12-05",
            "count": 1,
            "recipes": ["ostranders-sunday-buns"],
        }
        doc = json.loads(zf.read("recipes/ostranders-sunday-buns.json"))
        assert "picture" not in doc and "picture" not in doc[EXTENSION_KEY]
        assert doc[EXTENSION_KEY]["pictures"] == [rel1, rel2]

    # Public export excludes pictures by default
    pub_no_pics = export_zip([saved_fam], public=True, media=src_media, today="2026-12-05")
    with zipfile.ZipFile(io.BytesIO(pub_no_pics), "r") as zf:
        assert not any(n.startswith("pictures/") for n in zf.namelist())

    # Public export with include_pictures=True uses public id (no private names in paths)
    pub_with_pics = export_zip(
        [saved_fam],
        public=True,
        media=src_media,
        include_pictures=True,
        today="2026-12-05",
    )
    with zipfile.ZipFile(io.BytesIO(pub_with_pics), "r") as zf:
        for name in zf.namelist():
            assert "ostrander" not in name.casefold()
        pic_names = [n for n in zf.namelist() if n.startswith("pictures/")]
        assert len(pic_names) == 2
        assert all(n.startswith("pictures/sunday-buns/") for n in pic_names)

    # Read zip: ImportItem.markdown has no ## Picture, cleaned bytes attached
    bundle = read_zip(priv_zip)
    assert len(bundle.items) == 1
    item = bundle.items[0]
    assert item.problem is None
    assert item.markdown is not None and "## Picture" not in item.markdown
    assert len(item.pictures) == 2
    assert item.picture_problems == ()
    assert bundle.ignored == ()

    # Import into fresh DB (add + keep-both + replace without pictures + replace with pictures)
    dst_db = tmp_path / "dst.db"
    dst_media = MediaStore(tmp_path / "dst-media")
    with open_store(dst_db) as st:
        res_add = apply_import(st, bundle, media=dst_media)
        assert res_add.added == ["ostranders-sunday-buns"]
        assert res_add.pictures_added == 2
        assert res_add.picture_failures == []
        imported = st.get("ostranders-sunday-buns")
        assert imported is not None
        assert recipe_pictures(imported) == [rel1, rel2]
        assert dst_media.exists(rel1) and dst_media.exists(rel2)

        # Keep-both stores pictures under new id (-2)
        res_keep = apply_import(
            st,
            bundle,
            choices={"ostranders-sunday-buns": "keep"},
            media=dst_media,
        )
        assert res_keep.kept_both == [("ostranders-sunday-buns", "ostranders-sunday-buns-2")]
        assert res_keep.pictures_added == 2
        kept_rec = st.get("ostranders-sunday-buns-2")
        assert kept_rec is not None
        kept_pics = recipe_pictures(kept_rec)
        assert len(kept_pics) == 2
        assert all(p.startswith("pictures/ostranders-sunday-buns-2/") for p in kept_pics)
        assert all(dst_media.exists(p) for p in kept_pics)

        # Replace with picture-less zip must NOT wipe existing family photos
        no_pic_zip = export_zip([saved_fam], public=False, media=None)
        no_pic_bundle = read_zip(no_pic_zip)
        res_rep_nopic = apply_import(
            st,
            no_pic_bundle,
            choices={"ostranders-sunday-buns": "replace"},
            media=dst_media,
        )
        assert res_rep_nopic.replaced == ["ostranders-sunday-buns"]
        assert res_rep_nopic.pictures_added == 0
        after_nopic = st.get("ostranders-sunday-buns")
        assert after_nopic is not None
        assert recipe_pictures(after_nopic) == [rel1, rel2]
        assert dst_media.exists(rel1) and dst_media.exists(rel2)

        # Replace with a new picture deletes old unreferenced managed files
        webp3 = _make_webp_vp8(width=32, height=24)
        tmp_media = MediaStore(tmp_path / "tmp-media")
        rel3 = tmp_media.save("ostranders-sunday-buns", webp3)
        rec_new_pic = _make_recipe(
            "ostranders-sunday-buns",
            "Updated Buns",
            picture=rel3,
        )
        new_pic_bundle = read_zip(export_zip([rec_new_pic], media=tmp_media))
        res_rep_pic = apply_import(
            st,
            new_pic_bundle,
            choices={"ostranders-sunday-buns": "replace"},
            media=dst_media,
        )
        assert res_rep_pic.replaced == ["ostranders-sunday-buns"]
        assert res_rep_pic.pictures_added == 1
        assert recipe_pictures(st.get("ostranders-sunday-buns")) == [rel3]  # type: ignore[arg-type]
        assert dst_media.exists(rel3)
        assert not dst_media.exists(rel1)
        assert not dst_media.exists(rel2)


def test_read_zip_bad_pictures_never_fail_recipe_and_limits() -> None:
    good_png = _make_png()
    good_hash = hashlib.sha256(good_png).hexdigest()[:16]
    good_path = f"pictures/sunday-buns/{good_hash}.png"
    bad_ext_path = f"pictures/sunday-buns/{good_hash}.jpg"  # PNG bytes under .jpg
    corrupt_path = "pictures/sunday-buns/aaaaaaaaaaaaaaaa.jpg"
    missing_path = "pictures/sunday-buns/bbbbbbbbbbbbbbbb.png"
    orphan_path = "pictures/sunday-buns/cccccccccccccccc.png"

    rec_doc = recipe_to_json(_make_recipe())
    rec_doc[EXTENSION_KEY]["pictures"] = [
        good_path,
        123,
        "pictures/other-recipe/1111111111111111.png",
        missing_path,
        corrupt_path,
        bad_ext_path,
    ]
    manifest = {
        "format": FORMAT_NAME,
        "version": FORMAT_VERSION,
        "public": False,
        "exported": "2026-12-05",
        "count": 1,
        "recipes": ["sunday-buns"],
    }

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest).encode("utf-8"))
        zf.writestr("recipes/sunday-buns.json", json.dumps(rec_doc).encode("utf-8"))
        zf.writestr(good_path, good_png)
        zf.writestr(corrupt_path, b"not-a-jpeg")
        zf.writestr(bad_ext_path, good_png)
        zf.writestr(orphan_path, good_png)

    bundle = read_zip(buf.getvalue())
    item = bundle.items[0]
    assert item.problem is None  # Recipe still imports!
    assert len(item.pictures) == 1
    assert item.pictures[0][0] == good_path
    assert len(item.picture_problems) == 5
    assert orphan_path in bundle.ignored

    # max_image_bytes applies to pictures/ entries separately from max_entry_bytes
    assert DEFAULT_LIMITS.max_image_bytes == MAX_IMAGE_BYTES
    with pytest.raises(ShareError):
        read_zip(buf.getvalue(), limits=ShareLimits(max_image_bytes=10))


# ---------------------------------------------------------------------------
# Web routes, templates, print view, and CLI --media-dir
# ---------------------------------------------------------------------------


def test_web_pictures_story_print_export_import_and_security(tmp_path: Path) -> None:
    db_path = tmp_path / "recipes.db"
    media_dir = tmp_path / "custom-media"
    with open_store(db_path) as st:
        assert st.add_markdown(render_markdown(_make_recipe())) == []
        assert st.add_markdown(render_markdown(_make_recipe("other-dish", "Other Dish"))) == []

    app = create_app(db_path, media_dir=media_dir)
    assert app.state.media_dir == media_dir
    client = TestClient(app)
    token = app.state.csrf_token

    # :memory: app rejects picture uploads with 400
    mem_app = create_app(":memory:")
    assert mem_app.state.media_dir is None
    mem_client = TestClient(mem_app)
    r_mem = mem_client.post(
        "/recipes/sunday-buns/pictures",
        data={"csrf_token": mem_app.state.csrf_token},
        files={"file": ("a.png", _make_png(), "image/png")},
    )
    assert r_mem.status_code == 400
    assert "media folder" in r_mem.text.lower()

    # Recipe page omits empty #story, has #pictures section, no <img when no managed pictures
    page0 = client.get("/recipes/sunday-buns")
    assert page0.status_code == 200
    assert 'id="story"' not in page0.text
    assert 'id="story-edit"' in page0.text
    assert 'id="pictures"' in page0.text
    assert "<img" not in page0.text

    # Story update + CSRF check
    assert (
        client.post(
            "/recipes/sunday-buns/story",
            data={"story": "No CSRF"},
            follow_redirects=False,
        ).status_code
        == 403
    )
    r_story = client.post(
        "/recipes/sunday-buns/story",
        data={"csrf_token": token, "story": "Sunday morning <script>x</script> buns."},
        follow_redirects=False,
    )
    assert r_story.status_code == 303
    assert r_story.headers["location"] == "/recipes/sunday-buns?menu=story-edit"
    page_story = client.get("/recipes/sunday-buns")
    # Story sits in the Recipe info panel by default (Settings > On the recipe page)
    assert 'class="info-moved-story"' in page_story.text
    assert "&lt;script&gt;x&lt;/script&gt;" in page_story.text
    assert "<script>x</script>" not in page_story.text

    # Upload 2 pictures (spoofed filename & content-type ignored)
    jpg_dirty = _make_jpeg(
        extra_pre_segments=[
            _jpeg_segment(0xE1, b"Exif\x00\x00" + _build_exif_tiff(orientation=6, include_gps=True))
        ]
    )
    png_img = _make_png()

    # All-or-nothing: one good + one SVG -> 400, nothing saved
    r_bad_batch = client.post(
        "/recipes/sunday-buns/pictures",
        data={"csrf_token": token},
        files=[
            ("file", ("good.jpg", jpg_dirty, "image/jpeg")),
            ("file", ("evil.jpg", b"<svg onload=alert(1)></svg>", "image/jpeg")),
        ],
    )
    assert r_bad_batch.status_code == 400
    with open_store(db_path) as st:
        assert recipe_pictures(st.get("sunday-buns")) == []  # type: ignore[arg-type]

    # Unknown recipe -> 404
    assert (
        client.post(
            "/recipes/unknown-id/pictures",
            data={"csrf_token": token},
            files={"file": ("a.png", png_img, "image/png")},
        ).status_code
        == 404
    )

    # Valid upload of 2 files
    r_up = client.post(
        "/recipes/sunday-buns/pictures",
        data={"csrf_token": token},
        files=[
            ("file", ("../../evil_name.svg", jpg_dirty, "text/html")),
            ("file", ("second.bin", png_img, "application/octet-stream")),
        ],
        follow_redirects=False,
    )
    assert r_up.status_code == 303
    assert r_up.headers["location"] == "/recipes/sunday-buns?menu=picture-edit"

    with open_store(db_path) as st:
        pics = recipe_pictures(st.get("sunday-buns"))  # type: ignore[arg-type]
    assert len(pics) == 2
    assert pics[0].endswith(".jpg")
    assert pics[1].endswith(".png")

    # GET /pictures/... headers and stripped content
    pic_resp = client.get(f"/{pics[0]}")
    assert pic_resp.status_code == 200
    assert pic_resp.headers["content-type"] == MEDIA_TYPES["jpg"]
    assert pic_resp.headers["x-content-type-options"] == "nosniff"
    assert pic_resp.headers["cache-control"] == "private, max-age=31536000, immutable"
    assert pic_resp.headers["content-security-policy"] == "default-src 'none'"
    assert b"GPS-LAT" not in pic_resp.content

    # Hand-edited Markdown referencing another recipe's picture renders as text and is not served
    with open_store(db_path) as st:
        other_md = st.get_markdown("other-dish")
        hacked_md = other_md.replace(
            "## Ingredient List", f"## Picture\n\n![lead image]({pics[0]})\n\n## Ingredient List"
        )
        assert st.save_markdown("other-dish", hacked_md) == []
    other_page = client.get("/recipes/other-dish")
    assert "<img" not in other_page.text
    assert pics[0] in other_page.text
    fname = pics[0].rsplit("/", 1)[1]
    assert client.get(f"/pictures/other-dish/{fname}").status_code == 404

    # Make second picture lead
    r_lead = client.post(
        "/recipes/sunday-buns/pictures/lead",
        data={"csrf_token": token, "path": pics[1]},
        follow_redirects=False,
    )
    assert r_lead.status_code == 303
    with open_store(db_path) as st:
        pics_after_lead = recipe_pictures(st.get("sunday-buns"))  # type: ignore[arg-type]
    assert pics_after_lead == [pics[1], pics[0]]

    # Print view: off by default, on with picture=1 (lead only, toolbar toggle, size/style preserve)
    p_off = client.get("/recipes/sunday-buns/print?size=card&style=plain")
    assert p_off.status_code == 200
    assert "<img" not in p_off.text
    assert "Add picture" in p_off.text

    p_on = client.get("/recipes/sunday-buns/print?size=card&style=plain&picture=1")
    assert p_on.status_code == 200
    assert f'<img class="print-picture" src="/{pics[1]}"' in p_on.text
    assert pics[0] not in p_on.text  # extras never shown on print
    assert "Hide picture" in p_on.text
    assert "size=full&amp;style=plain&amp;picture=1" in p_on.text
    assert "size=card&amp;style=cute&amp;picture=1" in p_on.text

    # Index has public_pictures checkbox
    idx = client.get("/")
    assert 'name="public_pictures"' in idx.text

    # Delete picture removes from recipe AND deletes file on disk
    r_del = client.post(
        "/recipes/sunday-buns/pictures/delete",
        data={"csrf_token": token, "path": pics[0]},
        follow_redirects=False,
    )
    assert r_del.status_code == 303
    assert client.get(f"/{pics[0]}").status_code == 404
    assert not MediaStore(media_dir).exists(pics[0])

    # Web export (private includes picture; public excludes unless public_pictures=1)
    exp_priv = client.post(
        "/export", data={"csrf_token": token, "ids": ["sunday-buns"]}
    )
    assert exp_priv.status_code == 200
    with zipfile.ZipFile(io.BytesIO(exp_priv.content), "r") as zf:
        assert pics[1] in zf.namelist()

    exp_pub_default = client.post(
        "/export", data={"csrf_token": token, "ids": ["sunday-buns"], "public": "1"}
    )
    with zipfile.ZipFile(io.BytesIO(exp_pub_default.content), "r") as zf:
        assert not any(n.startswith("pictures/") for n in zf.namelist())

    exp_pub_pics = client.post(
        "/export",
        data={
            "csrf_token": token,
            "ids": ["sunday-buns"],
            "public": "1",
            "public_pictures": "1",
        },
    )
    with zipfile.ZipFile(io.BytesIO(exp_pub_pics.content), "r") as zf:
        assert pics[1] in zf.namelist()

    # Web import into a fresh DB restores pictures
    target_db = tmp_path / "target.db"
    target_media = tmp_path / "target-media"
    target_app = create_app(target_db, media_dir=target_media)
    target_client = TestClient(target_app)
    t_token = target_app.state.csrf_token

    prev = target_client.post(
        "/import",
        data={"csrf_token": t_token},
        files={"file": ("share.zip", exp_priv.content, "application/zip")},
    )
    assert prev.status_code == 200
    tok = next(iter(target_app.state.pending_imports))
    conf = target_client.post(
        "/import/confirm",
        data={"csrf_token": t_token, "token": tok},
    )
    assert conf.status_code == 200
    assert "Pictures added: 1" in conf.text
    assert target_client.get(f"/{pics[1]}").status_code == 200


def test_cli_serve_media_dir_flag(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import uvicorn

    captured: list[object] = []

    def fake_run(app: object, *, host: str, port: int) -> None:
        captured.append(app)

    monkeypatch.setattr(uvicorn, "run", fake_run)
    db_path = tmp_path / "cli.db"
    custom_media = tmp_path / "my-photos"

    rc = cli_main(["serve", "--db", str(db_path), "--media-dir", str(custom_media)])
    assert rc == 0
    out = capsys.readouterr().out
    assert str(custom_media) in out
    assert captured[-1].state.media_dir == custom_media  # type: ignore[attr-defined]


def test_real_pillow_images_lossless_strip_and_orientation() -> None:
    pil_image = pytest.importorskip("PIL.Image")
    pil_ops = pytest.importorskip("PIL.ImageOps")

    # 1. JPEG with EXIF Orientation 6, GPS, camera Make/Model, and progressive encoding
    img = pil_image.new("RGB", (24, 16), color=(180, 90, 40))
    img.putpixel((0, 0), (10, 200, 30))
    exif = img.getexif()
    exif[0x010F] = "PhoneCorp"  # Make
    exif[0x0110] = "Model 99"  # Model
    exif[0x0112] = 6  # Orientation = Rotate 90 CW
    exif[0x013B] = "Secret Artist"  # Artist
    exif[0x8825] = {1: "N", 3: "W"}  # GPSInfo sub-IFD
    for progressive in (False, True):
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=92, progressive=progressive, exif=exif.tobytes())
        raw_jpg = buf.getvalue()
        cleaned, ext = clean_image(raw_jpg)
        assert ext == "jpg"
        assert b"PhoneCorp" not in cleaned
        assert b"Model 99" not in cleaned
        assert clean_image(cleaned) == (cleaned, "jpg")

        orig_open = pil_image.open(io.BytesIO(raw_jpg))
        clean_open = pil_image.open(io.BytesIO(cleaned))
        assert clean_open.size == (24, 16)
        assert clean_open.getexif().get(0x0112) == 6
        assert 0x010F not in clean_open.getexif()
        assert 0x0110 not in clean_open.getexif()
        assert 0x8825 not in clean_open.getexif()
        # Transposed upright image matches original pixel-for-pixel
        assert pil_ops.exif_transpose(clean_open).tobytes() == pil_ops.exif_transpose(orig_open).tobytes()

    # 2. PNG with text metadata (tEXt/iTXt) and EXIF
    from PIL.PngImagePlugin import PngInfo

    png_info = PngInfo()
    png_info.add_text("Author", "Secret Photographer")
    png_info.add_itxt("Description", "Family Kitchen")
    buf_png = io.BytesIO()
    img.save(buf_png, format="PNG", pnginfo=png_info, exif=exif.tobytes())
    cleaned_png, ext_png = clean_image(buf_png.getvalue())
    assert ext_png == "png"
    assert b"Secret Photographer" not in cleaned_png
    assert b"Family Kitchen" not in cleaned_png
    assert b"PhoneCorp" not in cleaned_png
    reopened_png = pil_image.open(io.BytesIO(cleaned_png))
    assert reopened_png.tobytes() == img.tobytes()

    # 3. WebP (lossless and lossy) with EXIF and XMP
    for lossless in (True, False):
        buf_webp = io.BytesIO()
        img.save(
            buf_webp,
            format="WEBP",
            lossless=lossless,
            exif=exif.tobytes(),
            xmp=b"<x:xmpmeta>SECRET_XMP</x:xmpmeta>",
        )
        raw_webp = buf_webp.getvalue()
        cleaned_webp, ext_webp = clean_image(raw_webp)
        assert ext_webp == "webp"
        assert b"PhoneCorp" not in cleaned_webp
        assert b"SECRET_XMP" not in cleaned_webp
        assert clean_image(cleaned_webp) == (cleaned_webp, "webp")
        reopened_webp = pil_image.open(io.BytesIO(cleaned_webp))
        assert reopened_webp.size == (24, 16)
        if lossless:
            assert reopened_webp.tobytes() == img.tobytes()


def test_web_upload_edge_cases_and_read_zip_max_pictures(tmp_path: Path) -> None:
    db_path = tmp_path / "edges.db"
    media_dir = tmp_path / "edges-media"
    with open_store(db_path) as st:
        assert st.add_markdown(render_markdown(_make_recipe())) == []

    app = create_app(db_path, media_dir=media_dir)
    client = TestClient(app)
    token = app.state.csrf_token

    # No file -> 400
    assert (
        client.post("/recipes/sunday-buns/pictures", data={"csrf_token": token}).status_code
        == 400
    )

    # lead=1 makes first uploaded picture the lead even when recipe already has one
    p1 = _make_png(width=4, height=4)
    p2 = _make_png(width=5, height=5)
    p3 = _make_png(width=6, height=6)
    assert (
        client.post(
            "/recipes/sunday-buns/pictures",
            data={"csrf_token": token},
            files={"file": ("one.png", p1, "image/png")},
            follow_redirects=False,
        ).status_code
        == 303
    )
    assert (
        client.post(
            "/recipes/sunday-buns/pictures",
            data={"csrf_token": token, "lead": "1"},
            files=[
                ("file", ("two.png", p2, "image/png")),
                ("file", ("three.png", p3, "image/png")),
            ],
            follow_redirects=False,
        ).status_code
        == 303
    )
    with open_store(db_path) as st:
        pics = recipe_pictures(st.get("sunday-buns"))  # type: ignore[arg-type]
    h1 = hashlib.sha256(p1).hexdigest()[:16]
    h2 = hashlib.sha256(p2).hexdigest()[:16]
    h3 = hashlib.sha256(p3).hexdigest()[:16]
    assert pics == [
        f"pictures/sunday-buns/{h2}.png",
        f"pictures/sunday-buns/{h1}.png",
        f"pictures/sunday-buns/{h3}.png",
    ]

    # CSRF required on lead & delete endpoints
    assert (
        client.post("/recipes/sunday-buns/pictures/lead", data={"path": pics[1]}).status_code
        == 403
    )
    assert (
        client.post("/recipes/sunday-buns/pictures/delete", data={"path": pics[1]}).status_code
        == 403
    )

    # Unknown picture on lead/delete -> 400
    assert (
        client.post(
            "/recipes/sunday-buns/pictures/lead",
            data={"csrf_token": token, "path": "pictures/sunday-buns/0000000000000000.png"},
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/recipes/sunday-buns/pictures/delete",
            data={"csrf_token": token, "path": "pictures/sunday-buns/0000000000000000.png"},
        ).status_code
        == 400
    )

    # read_zip with > MAX_PICTURES keeps first 20 and reports problem
    many_pics: list[tuple[str, bytes]] = []
    for i in range(MAX_PICTURES + 2):
        img_bytes = _make_png(width=4 + i, height=4)
        h = hashlib.sha256(img_bytes).hexdigest()[:16]
        many_pics.append((f"pictures/sunday-buns/{h}.png", img_bytes))

    rec_doc = recipe_to_json(_make_recipe())
    rec_doc[EXTENSION_KEY]["pictures"] = [p for p, _ in many_pics]
    manifest = {
        "format": FORMAT_NAME,
        "version": FORMAT_VERSION,
        "public": False,
        "exported": "2026-12-05",
        "count": 1,
        "recipes": ["sunday-buns"],
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest).encode("utf-8"))
        zf.writestr("recipes/sunday-buns.json", json.dumps(rec_doc).encode("utf-8"))
        for path, raw in many_pics:
            zf.writestr(path, raw)

    bundle = read_zip(buf.getvalue())
    assert len(bundle.items[0].pictures) == MAX_PICTURES
    assert len(bundle.items[0].picture_problems) == 1
    assert bundle.items[0].problem is None

    # apply_import with media=None skips pictures cleanly
    fresh_db = tmp_path / "fresh_nomedia.db"
    with open_store(fresh_db) as st:
        res = apply_import(st, bundle, media=None)
        assert res.added == ["sunday-buns"]
        assert res.pictures_added == 0
        assert recipe_pictures(st.get("sunday-buns")) == []  # type: ignore[arg-type]



def test_replace_keeps_old_picture_when_new_one_cannot_be_saved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from recipeinator.media import MediaError, MediaStore
    from recipeinator.share import apply_import, export_zip, read_zip
    from recipeinator.store import open_store

    def png(shade: int) -> bytes:
        def chunk(kind: bytes, body: bytes) -> bytes:
            return struct.pack(">I", len(body)) + kind + body + struct.pack(
                ">I", zlib.crc32(kind + body)
            )

        return (
            b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes([0, shade])))
            + chunk(b"IEND", b"")
        )

    md = (
        "# Oat Bars\n\n## Recipe Info\n\n| Field | Value |\n|---|---|\n"
        "| Recipe ID | oat-bars |\n\n## Ingredient List\n\n"
        "| Amount | Unit | Ingredient | Preparation |\n|---:|---|---|---|\n"
        "| 1 | cup | oats |  |\n\n## Instructions\n\n1. Mix.\n"
    )
    store = open_store(tmp_path / "r.db")
    assert not store.add_markdown(md)
    media = MediaStore(tmp_path / "media")
    new_path = media.save("oat-bars", png(200))
    store.add_picture("oat-bars", new_path)
    data = export_zip([store.get("oat-bars")], media=media)
    store.remove_picture("oat-bars", new_path)
    media.delete(new_path)
    old_path = media.save("oat-bars", png(10))
    store.add_picture("oat-bars", old_path)

    def refuse(*args: object, **kwargs: object) -> str:
        raise MediaError("disk full")

    monkeypatch.setattr(media, "save", refuse)
    result = apply_import(
        store, read_zip(data), {"oat-bars": "replace"}, media=media
    )

    assert result.picture_failures
    assert store.get("oat-bars").picture == old_path
    assert (tmp_path / "media" / old_path).is_file()
