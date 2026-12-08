"""Tesseract OCR converter plugin for recipe image files."""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

FALLBACK_PATHS: tuple[Path, ...] = (
    Path("C:/Program Files/Tesseract-OCR/tesseract.exe"),
)


def find_tesseract() -> str | None:
    """Locate the Tesseract executable on PATH or known fallback paths."""
    found = shutil.which("tesseract")
    if found:
        return found
    for candidate in FALLBACK_PATHS:
        if candidate.is_file():
            return str(candidate)
    return None


def _default_run(argv: list[str]) -> str:
    result = subprocess.run(argv, check=True, timeout=120, capture_output=True)
    return result.stdout.decode("utf-8", errors="replace")


class ImageOcr:
    name: str = "image_ocr"
    extensions: tuple[str, ...] = (".png", ".jpg", ".jpeg", ".heic", ".gif", ".webp")

    def __init__(self, run: Callable[[list[str]], str] | None = None) -> None:
        self._run: Callable[[list[str]], str] = run or _default_run

    def available(self) -> bool:
        return find_tesseract() is not None

    def convert(self, path: Path) -> str:
        path = Path(path)
        if not path.is_file():
            raise FileNotFoundError(f"File not found: {path}")

        exe = find_tesseract() or "tesseract"
        argv = [exe, str(path), "stdout"]

        try:
            raw = self._run(argv)
        except Exception as err:
            raise RuntimeError(
                f"tesseract could not read {path.name}: {err}"
            ) from err

        cleaned = raw.replace("\r\n", "\n").replace("\r", "\n").replace("\f", "")
        if not cleaned.strip():
            raise RuntimeError(f"tesseract found no text in {path.name}")

        return cleaned


PLUGINS = [ImageOcr()]
