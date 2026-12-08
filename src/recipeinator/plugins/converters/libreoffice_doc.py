"""LibreOffice-backed converter plugin for legacy .doc files."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path

FALLBACK_PATHS: tuple[Path, ...] = (
    Path("/Applications/LibreOffice.app/Contents/MacOS/soffice"),
    Path("C:/Program Files/LibreOffice/program/soffice.exe"),
)


def find_soffice() -> str | None:
    """Locate the LibreOffice soffice executable on PATH or known fallback paths."""
    found = shutil.which("soffice")
    if found:
        return found
    for candidate in FALLBACK_PATHS:
        if candidate.is_file():
            return str(candidate)
    return None


def _default_run(argv: list[str]) -> None:
    subprocess.run(argv, check=True, timeout=120, capture_output=True)


class LibreOfficeDoc:
    name: str = "libreoffice_doc"
    extensions: tuple[str, ...] = (".doc", ".rtf", ".odt")

    def __init__(self, run: Callable[[list[str]], None] | None = None) -> None:
        self._run: Callable[[list[str]], None] = run or _default_run

    def available(self) -> bool:
        return find_soffice() is not None

    def convert(self, path: Path) -> str:
        path = Path(path)
        if not path.is_file():
            raise FileNotFoundError(f"File not found: {path}")

        exe = find_soffice() or "soffice"

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp_dir:
            tmp = Path(tmp_dir)
            outdir = tmp / "out"
            outdir.mkdir()
            profile_uri = (tmp / "profile").as_uri()

            argv = [
                exe,
                f"-env:UserInstallation={profile_uri}",
                "--headless",
                "--convert-to",
                "txt:Text (encoded):UTF8",
                "--outdir",
                str(outdir),
                str(path),
            ]

            try:
                self._run(argv)
            except Exception as err:
                raise RuntimeError(
                    f"libreoffice could not convert {path.name}: {err}"
                ) from err

            produced = outdir / f"{path.stem}.txt"
            if not produced.is_file():
                raise RuntimeError(f"libreoffice produced no output for {path.name}")

            text = produced.read_bytes().decode("utf-8-sig")
            return text.replace("\r\n", "\n").replace("\r", "\n")


PLUGINS = [LibreOfficeDoc()]
