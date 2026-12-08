"""MarkItDown-backed converter plugin for DOCX, PDF, and HTML files."""

from __future__ import annotations

from pathlib import Path
from typing import Any


class MarkItDownConverter:
    name: str = "markitdown"
    extensions: tuple[str, ...] = (".docx", ".pdf", ".html", ".htm")

    def __init__(self) -> None:
        self._md: Any = None

    def available(self) -> bool:
        try:
            import markitdown  # noqa: F401
        except Exception:
            return False
        return True

    def convert(self, path: Path) -> str:
        path = Path(path)
        if not path.is_file():
            raise FileNotFoundError(f"File not found: {path}")
        if not self.available():
            raise RuntimeError("markitdown is not installed")

        if self._md is None:
            from markitdown import MarkItDown

            self._md = MarkItDown(enable_plugins=False)

        try:
            result = self._md.convert_local(path)
        except Exception as err:
            raise RuntimeError(
                f"markitdown could not convert {path.name}: {err}"
            ) from err

        return result.markdown.replace("\r\n", "\n").replace("\r", "\n")


PLUGINS = [MarkItDownConverter()]
