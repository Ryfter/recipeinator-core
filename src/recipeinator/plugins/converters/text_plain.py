"""Plain-text and Markdown converter plugin."""

from __future__ import annotations

import codecs
from pathlib import Path


def decode_text(data: bytes) -> str:
    """Decode raw bytes to str using BOM, strict UTF-8, or cp1252 fallback, normalizing line endings."""
    if data.startswith(codecs.BOM_UTF8):
        text = data[len(codecs.BOM_UTF8) :].decode("utf-8", errors="replace")
    elif data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        text = data.decode("utf-16", errors="replace")
    else:
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            text = data.decode("cp1252", errors="replace")

    return text.replace("\r\n", "\n").replace("\r", "\n")


class TextPlain:
    name: str = "text_plain"
    extensions: tuple[str, ...] = (".txt", ".md")

    def available(self) -> bool:
        return True

    def convert(self, path: Path) -> str:
        return decode_text(Path(path).read_bytes())


PLUGINS = [TextPlain()]
