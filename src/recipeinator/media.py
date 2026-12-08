"""Stdlib-only recipe picture validation, lossless metadata stripping, and storage."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import re
import struct
import tempfile
import zlib

MEDIA_ENV = "RECIPEINATOR_MEDIA"
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_IMAGE_PIXELS = 64_000_000
MAX_PICTURES = 20

MEDIA_TYPES: dict[str, str] = {
    "jpg": "image/jpeg",
    "png": "image/png",
    "webp": "image/webp",
}

_KIND_TO_EXT: dict[str, str] = {
    "jpeg": "jpg",
    "png": "png",
    "webp": "webp",
}

_RECIPE_ID_RE = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*", re.ASCII)

PICTURE_PATH_RE = re.compile(
    r"pictures/([a-z0-9]+(?:-[a-z0-9]+)*)/([0-9a-f]{16}\.(?:jpg|png|webp))",
    re.ASCII,
)

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_PNG_KEEP_CHUNKS: frozenset[bytes] = frozenset(
    {
        b"IHDR",
        b"PLTE",
        b"IDAT",
        b"IEND",
        b"tRNS",
        b"cHRM",
        b"gAMA",
        b"iCCP",
        b"sBIT",
        b"sRGB",
        b"cICP",
        b"mDCV",
        b"cLLI",
        b"bKGD",
        b"pHYs",
        b"acTL",
        b"fcTL",
        b"fdAT",
    }
)

_WEBP_KEEP_CHUNKS: frozenset[bytes] = frozenset(
    {b"VP8X", b"VP8 ", b"VP8L", b"ALPH", b"ANIM", b"ANMF", b"ICCP"}
)

_JPEG_SOF_MARKERS: frozenset[int] = frozenset(
    {
        0xC0,
        0xC1,
        0xC2,
        0xC3,
        0xC5,
        0xC6,
        0xC7,
        0xC9,
        0xCA,
        0xCB,
        0xCD,
        0xCE,
        0xCF,
    }
)


class MediaError(ValueError):
    """Raised when a picture payload or managed picture path is invalid."""


def default_media_dir(db_path: Path | str) -> Path | None:
    """Return the media directory for db_path, or None for in-memory databases."""
    env_path = os.environ.get(MEDIA_ENV)
    if env_path:
        return Path(env_path)
    if str(db_path) == ":memory:":
        return None
    p = Path(db_path)
    return p.with_name(f"{p.stem}-media")


def sniff_image_type(data: bytes) -> str | None:
    """Identify image format strictly by magic bytes: 'jpeg', 'png', 'webp', or None."""
    if not isinstance(data, (bytes, bytearray, memoryview)):
        return None
    raw = bytes(data) if not isinstance(data, bytes) else data
    if raw.startswith(b"\xff\xd8\xff"):
        return "jpeg"
    if raw.startswith(_PNG_SIGNATURE):
        return "png"
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "webp"
    return None


def is_managed_path(path: str, recipe_id: str) -> bool:
    """Return True iff path is a managed picture path belonging to recipe_id."""
    if not isinstance(path, str) or not isinstance(recipe_id, str):
        return False
    match = PICTURE_PATH_RE.fullmatch(path)
    return match is not None and match.group(1) == recipe_id


# ---------------------------------------------------------------------------
# EXIF Orientation helpers (JPEG)
# ---------------------------------------------------------------------------


def _parse_exif_orientation(tiff: bytes) -> int | None:
    """Read IFD0 Orientation tag (0x0112, SHORT) from a TIFF block; never raises."""
    try:
        if len(tiff) < 8:
            return None
        order = tiff[:2]
        if order == b"II":
            endian = "<"
        elif order == b"MM":
            endian = ">"
        else:
            return None

        magic = struct.unpack_from(endian + "H", tiff, 2)[0]
        if magic != 42:
            return None

        ifd_off = struct.unpack_from(endian + "I", tiff, 4)[0]
        if ifd_off < 8 or ifd_off + 2 > len(tiff):
            return None

        num_entries = struct.unpack_from(endian + "H", tiff, ifd_off)[0]
        entry_base = ifd_off + 2
        for i in range(num_entries):
            off = entry_base + i * 12
            if off + 12 > len(tiff):
                break
            tag, typ, count = struct.unpack_from(endian + "HHI", tiff, off)
            if tag == 0x0112:
                if typ == 3 and count == 1:
                    val = struct.unpack_from(endian + "H", tiff, off + 8)[0]
                    if 1 <= val <= 8:
                        return val
                return None
    except (struct.error, IndexError, ValueError):
        return None
    return None


def _build_orientation_app1(orientation: int) -> bytes:
    """Build a minimal APP1 EXIF segment containing only IFD0 Orientation."""
    # Little-endian TIFF: 8-byte header + 2-byte count + 12-byte entry + 4-byte next IFD = 26 bytes
    tiff = (
        b"II"
        + struct.pack("<HI", 42, 8)
        + struct.pack("<H", 1)
        + struct.pack("<HHIHH", 0x0112, 3, 1, orientation, 0)
        + struct.pack("<I", 0)
    )
    payload = b"Exif\x00\x00" + tiff
    return b"\xff\xe1" + struct.pack(">H", len(payload) + 2) + payload


# ---------------------------------------------------------------------------
# Format-specific lossless strippers + header dimension readers
# ---------------------------------------------------------------------------


def _strip_jpeg(data: bytes) -> tuple[bytes, int, int]:
    n = len(data)
    if n < 4 or data[:2] != b"\xff\xd8":
        raise MediaError("invalid JPEG header")

    pos = 2
    pre_sos: list[tuple[int, bytes]] = []
    post_sos: list[bytes] = []
    seen_sos = False
    seen_eoi = False
    seen_exif = False
    orientation: int | None = None
    dims: tuple[int, int] | None = None

    while pos < n:
        if data[pos] != 0xFF:
            raise MediaError("invalid JPEG marker alignment")
        while pos < n and data[pos] == 0xFF:
            pos += 1
        if pos >= n:
            raise MediaError("truncated JPEG marker")

        marker = data[pos]
        pos += 1

        if marker == 0x00 or marker == 0xD8:
            raise MediaError("unexpected JPEG marker")

        if marker == 0xD9:  # EOI
            if seen_sos:
                post_sos.append(b"\xff\xd9")
            seen_eoi = True
            break

        if marker == 0x01 or 0xD0 <= marker <= 0xD7:
            seg = b"\xff" + bytes([marker])
            if seen_sos:
                post_sos.append(seg)
            else:
                pre_sos.append((marker, seg))
            continue

        if pos + 2 > n:
            raise MediaError("truncated JPEG segment length")
        seg_len = struct.unpack_from(">H", data, pos)[0]
        if seg_len < 2 or pos + seg_len > n:
            raise MediaError("truncated or invalid JPEG segment")

        payload = data[pos + 2 : pos + seg_len]
        seg_bytes = b"\xff" + bytes([marker]) + data[pos : pos + seg_len]
        pos += seg_len

        if not seen_sos:
            if marker == 0xDA:  # SOS
                seen_sos = True
                post_sos.append(seg_bytes)
                entropy, pos = _scan_jpeg_entropy(data, pos)
                post_sos.append(entropy)
            elif marker == 0xE0:  # APP0: keep a bare JFIF header; its thumbnail can show the uncropped picture
                if payload.startswith(b"JFIF\x00") and len(payload) >= 12:
                    pre_sos.append((marker, b"\xff\xe0\x00\x10" + payload[:12] + b"\x00\x00"))
            elif marker == 0xE1:  # APP1 (EXIF / XMP)
                if not seen_exif and payload.startswith(b"Exif\x00\x00"):
                    seen_exif = True
                    orientation = _parse_exif_orientation(payload[6:])
            elif marker == 0xE2:  # APP2 (ICC_PROFILE only)
                if payload.startswith(b"ICC_PROFILE\x00"):
                    pre_sos.append((marker, seg_bytes))
            elif marker == 0xEE:  # APP14 (Adobe)
                pre_sos.append((marker, seg_bytes))
            elif 0xE3 <= marker <= 0xEF or marker == 0xFE:  # other APPn / COM
                pass
            else:
                if marker in _JPEG_SOF_MARKERS:
                    if len(payload) < 6:
                        raise MediaError("truncated JPEG frame header")
                    height, width = struct.unpack_from(">HH", payload, 1)
                    if dims is None:
                        dims = (width, height)
                pre_sos.append((marker, seg_bytes))
        else:
            if marker == 0xDA:  # subsequent SOS (progressive)
                post_sos.append(seg_bytes)
                entropy, pos = _scan_jpeg_entropy(data, pos)
                post_sos.append(entropy)
            elif 0xE0 <= marker <= 0xEF or marker == 0xFE:
                # Drop APPn / COM after SOS
                pass
            else:
                if marker == 0xDC and len(payload) >= 2 and dims is not None and dims[1] == 0:
                    dnl_h = struct.unpack_from(">H", payload, 0)[0]
                    dims = (dims[0], dnl_h)
                post_sos.append(seg_bytes)

    if not seen_sos:
        raise MediaError("JPEG missing image scan data (SOS)")
    if dims is None:
        raise MediaError("JPEG missing frame header (SOF)")
    if not seen_eoi:
        raise MediaError("JPEG missing end-of-image marker (EOI)")

    out: list[bytes] = [b"\xff\xd8"]
    orient_seg = (
        _build_orientation_app1(orientation)
        if orientation is not None and 2 <= orientation <= 8
        else None
    )

    if orient_seg is not None:
        inserted = False
        for marker, seg_bytes in pre_sos:
            out.append(seg_bytes)
            if not inserted and marker == 0xE0:
                out.append(orient_seg)
                inserted = True
        if not inserted:
            out.insert(1, orient_seg)
    else:
        for _, seg_bytes in pre_sos:
            out.append(seg_bytes)

    out.extend(post_sos)
    return b"".join(out), dims[0], dims[1]


def _scan_jpeg_entropy(data: bytes, start: int) -> tuple[bytes, int]:
    """Scan entropy-coded bytes after SOS until the next non-RST marker."""
    n = len(data)
    pos = start
    while pos < n:
        ff_pos = data.find(b"\xff", pos)
        if ff_pos == -1:
            raise MediaError("truncated JPEG entropy data")
        nxt = ff_pos + 1
        if nxt >= n:
            raise MediaError("truncated JPEG entropy data")
        b = data[nxt]
        if b == 0x00 or 0xD0 <= b <= 0xD7:
            pos = nxt + 1
            continue
        if b == 0xFF:
            p = nxt
            while p < n and data[p] == 0xFF:
                p += 1
            if p >= n:
                raise MediaError("truncated JPEG entropy data")
            if 0xD0 <= data[p] <= 0xD7:
                pos = p + 1
                continue
            return data[start:ff_pos], ff_pos
        return data[start:ff_pos], ff_pos
    raise MediaError("truncated JPEG entropy data")


def _strip_png(data: bytes) -> tuple[bytes, int, int]:
    n = len(data)
    if n < 8 or not data.startswith(_PNG_SIGNATURE):
        raise MediaError("invalid PNG signature")

    pos = 8
    out: list[bytes] = [_PNG_SIGNATURE]
    dims: tuple[int, int] | None = None
    first = True
    seen_iend = False

    while pos < n:
        if pos + 12 > n:
            raise MediaError("truncated PNG chunk header")
        length = struct.unpack_from(">I", data, pos)[0]
        ctype = data[pos + 4 : pos + 8]
        chunk_end = pos + 12 + length
        if chunk_end > n:
            raise MediaError("truncated PNG chunk data")

        stored_crc = struct.unpack_from(">I", data, pos + 8 + length)[0]
        calc_crc = zlib.crc32(data[pos + 4 : pos + 8 + length]) & 0xFFFFFFFF
        if stored_crc != calc_crc:
            raise MediaError(f"PNG CRC mismatch in {ctype!r} chunk")

        if first:
            if ctype != b"IHDR" or length != 13:
                raise MediaError("PNG must start with a 13-byte IHDR chunk")
            width, height = struct.unpack_from(">II", data, pos + 8)
            dims = (width, height)
            first = False

        if ctype in _PNG_KEEP_CHUNKS:
            out.append(data[pos:chunk_end])

        pos = chunk_end
        if ctype == b"IEND":
            if length != 0:
                raise MediaError("PNG IEND chunk must be empty")
            seen_iend = True
            break

    if dims is None or not seen_iend:
        raise MediaError("truncated PNG missing IHDR or IEND")

    return b"".join(out), dims[0], dims[1]


def _strip_webp(data: bytes) -> tuple[bytes, int, int]:
    n = len(data)
    if n < 12 or data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        raise MediaError("invalid WebP header")

    riff_size = struct.unpack_from("<I", data, 4)[0]
    if riff_size < 4 or 8 + riff_size > n:
        raise MediaError("invalid or truncated WebP RIFF size")

    end = 8 + riff_size
    pos = 12
    kept: list[bytes] = []
    has_image = False
    vp8x_dims: tuple[int, int] | None = None
    vp8l_dims: tuple[int, int] | None = None
    vp8_dims: tuple[int, int] | None = None

    while pos < end:
        if pos + 8 > end:
            raise MediaError("truncated WebP chunk header")
        fourcc = data[pos : pos + 4]
        size = struct.unpack_from("<I", data, pos + 4)[0]
        padded = size + (size & 1)
        if pos + 8 + padded > end:
            raise MediaError("truncated WebP chunk data")

        payload = data[pos + 8 : pos + 8 + size]
        pad_byte = data[pos + 8 + size : pos + 8 + padded]
        pos += 8 + padded

        if fourcc == b"VP8X":
            if size != 10:
                raise MediaError("invalid WebP VP8X chunk length")
            # Clear EXIF (0x08) and XMP (0x04) feature flags.
            flags = payload[0] & ~(0x08 | 0x04)
            new_payload = bytes([flags]) + payload[1:]
            w = (payload[4] | (payload[5] << 8) | (payload[6] << 16)) + 1
            h = (payload[7] | (payload[8] << 8) | (payload[9] << 16)) + 1
            vp8x_dims = (w, h)
            kept.append(fourcc + struct.pack("<I", size) + new_payload)
        elif fourcc in _WEBP_KEEP_CHUNKS:
            if fourcc == b"VP8 ":
                has_image = True
                if len(payload) < 10:
                    raise MediaError("truncated WebP VP8 frame")
                if (payload[0] & 0x01) != 0 or payload[3:6] != b"\x9d\x01\x2a":
                    raise MediaError("invalid WebP VP8 keyframe")
                raw_w, raw_h = struct.unpack_from("<HH", payload, 6)
                if vp8_dims is None:
                    vp8_dims = (raw_w & 0x3FFF, raw_h & 0x3FFF)
            elif fourcc == b"VP8L":
                has_image = True
                if len(payload) < 5 or payload[0] != 0x2F:
                    raise MediaError("invalid WebP VP8L header")
                bits = struct.unpack_from("<I", payload, 1)[0]
                if vp8l_dims is None:
                    vp8l_dims = ((bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1)
            elif fourcc == b"ANMF":
                has_image = True
            kept.append(fourcc + struct.pack("<I", size) + payload + pad_byte)

    if not has_image:
        raise MediaError("WebP missing image data chunk")

    dims = vp8x_dims or vp8l_dims or vp8_dims
    if dims is None:
        raise MediaError("WebP missing dimension header")

    body = b"WEBP" + b"".join(kept)
    cleaned = b"RIFF" + struct.pack("<I", len(body)) + body
    return cleaned, dims[0], dims[1]


def _strip_and_measure(data: bytes, kind: str) -> tuple[bytes, int, int]:
    try:
        if kind == "jpeg":
            return _strip_jpeg(data)
        if kind == "png":
            return _strip_png(data)
        if kind == "webp":
            return _strip_webp(data)
    except (struct.error, IndexError) as exc:
        raise MediaError(f"malformed {kind.upper()} picture: {exc}") from exc
    raise MediaError(f"unsupported picture kind: {kind!r}")


def strip_metadata(data: bytes, kind: str) -> bytes:
    """Losslessly strip metadata from JPEG, PNG, or WebP bytes without decoding pixels."""
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise MediaError("picture data must be bytes")
    raw = bytes(data) if not isinstance(data, bytes) else data
    cleaned, _, _ = _strip_and_measure(raw, kind)
    return cleaned


def clean_image(data: bytes) -> tuple[bytes, str]:
    """Validate size, magic type, structure, and pixel cap; return (cleaned_bytes, ext)."""
    if not isinstance(data, (bytes, bytearray, memoryview)):
        raise MediaError("picture data must be bytes")
    raw = bytes(data) if not isinstance(data, bytes) else data
    if len(raw) > MAX_IMAGE_BYTES:
        raise MediaError(
            f"picture is too large ({len(raw)} bytes; max {MAX_IMAGE_BYTES} bytes)"
        )
    kind = sniff_image_type(raw)
    if kind is None:
        raise MediaError("not a supported picture; use JPEG, PNG or WebP")
    cleaned, width, height = _strip_and_measure(raw, kind)
    if width <= 0 or height <= 0:
        raise MediaError(f"invalid picture pixel dimensions ({width}x{height})")
    if width * height > MAX_IMAGE_PIXELS:
        raise MediaError(
            f"picture exceeds maximum pixel count ({width}x{height} > {MAX_IMAGE_PIXELS} pixels)"
        )
    return cleaned, _KIND_TO_EXT[kind]


# ---------------------------------------------------------------------------
# MediaStore
# ---------------------------------------------------------------------------


class MediaStore:
    """Filesystem store for cleaned recipe pictures under <root>/pictures/<recipe-id>/."""

    def __init__(self, root: Path | str) -> None:
        self.root = Path(root)

    def _pictures_root_resolved(self) -> Path:
        return self.root.resolve() / "pictures"

    def _check_safe_dirs(self, recipe_id: str) -> Path:
        pictures_dir = self.root / "pictures"
        if pictures_dir.is_symlink():
            raise MediaError("symlinked pictures folder is not allowed")
        recipe_dir = pictures_dir / recipe_id
        if recipe_dir.is_symlink():
            raise MediaError("symlinked recipe picture folder is not allowed")
        pictures_resolved = self._pictures_root_resolved()
        recipe_resolved = recipe_dir.resolve()
        if not recipe_resolved.is_relative_to(pictures_resolved):
            raise MediaError("recipe picture folder escapes media root")
        return recipe_dir

    def path_for(self, rel_path: str) -> Path:
        """Validate a managed relative path and return its filesystem Path inside root."""
        if not isinstance(rel_path, str):
            raise MediaError("invalid picture path")
        match = PICTURE_PATH_RE.fullmatch(rel_path)
        if match is None:
            raise MediaError(f"invalid picture path: {rel_path!r}")
        recipe_id, filename = match.group(1), match.group(2)
        recipe_dir = self._check_safe_dirs(recipe_id)
        target = recipe_dir / filename
        if target.is_symlink():
            raise MediaError("symlinked picture file is not allowed")
        if not target.resolve().is_relative_to(self._pictures_root_resolved()):
            raise MediaError("picture path escapes media root")
        return target

    def save(self, recipe_id: str, data: bytes) -> str:
        """Clean and atomically store a picture for recipe_id; return its managed rel path."""
        if not isinstance(recipe_id, str) or _RECIPE_ID_RE.fullmatch(recipe_id) is None:
            raise MediaError(f"invalid recipe_id: {recipe_id!r}")

        cleaned, ext = clean_image(data)
        digest = hashlib.sha256(cleaned).hexdigest()[:16]
        filename = f"{digest}.{ext}"
        rel_path = f"pictures/{recipe_id}/{filename}"

        # Reject pre-planted symlinks before touching the filesystem.
        recipe_dir = self._check_safe_dirs(recipe_id)
        recipe_dir.mkdir(parents=True, exist_ok=True)
        # Re-verify after directory creation.
        recipe_dir = self._check_safe_dirs(recipe_id)

        target = recipe_dir / filename
        if target.is_symlink():
            raise MediaError("symlinked picture file is not allowed")
        if not target.resolve().is_relative_to(self._pictures_root_resolved()):
            raise MediaError("picture path escapes media root")

        if target.exists():
            if not target.is_file():
                raise MediaError(f"picture target is not a regular file: {rel_path!r}")
            return rel_path

        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                dir=recipe_dir, prefix=".tmp-", delete=False
            ) as tmp:
                tmp_path = Path(tmp.name)
                tmp.write(cleaned)
                tmp.flush()
            os.replace(tmp_path, target)
            tmp_path = None
        finally:
            if tmp_path is not None:
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

        return rel_path

    def exists(self, rel_path: str) -> bool:
        """Return True iff rel_path is a valid managed path pointing to a regular file."""
        try:
            target = self.path_for(rel_path)
        except MediaError:
            return False
        return target.is_file() and not target.is_symlink()

    def read(self, rel_path: str) -> bytes:
        """Read bytes of a managed picture; raises MediaError or FileNotFoundError."""
        target = self.path_for(rel_path)
        return target.read_bytes()

    def delete(self, rel_path: str) -> bool:
        """Delete a managed picture file; return True if removed. Raises MediaError on invalid path."""
        target = self.path_for(rel_path)
        if not target.exists():
            return False
        try:
            target.unlink()
        except FileNotFoundError:
            return False
        try:
            target.parent.rmdir()
        except OSError:
            pass
        return True
