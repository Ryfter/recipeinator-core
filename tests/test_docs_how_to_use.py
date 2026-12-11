"""The household how-to guide ships in the public edition: its images exist and it holds no personal details."""

from __future__ import annotations

import re
from pathlib import Path

DOCS = Path(__file__).resolve().parents[1] / "docs"
GUIDE = DOCS / "how-to-use.md"
IMAGE_RE = re.compile(r"!\[[^\]]*\]\(([^)\s]+)\)")

# Built from pieces so this file does not itself contain an address-shaped string.
_LOCAL = r"[A-Za-z0-9._%+-]+"
_DOMAIN = r"[A-Za-z0-9.-]+\.[A-Za-z]{2,}"
EMAIL_RE = re.compile(_LOCAL + re.escape("@") + _DOMAIN)


def _text() -> str:
    return GUIDE.read_text(encoding="utf-8")


def test_guide_exists_and_references_images() -> None:
    assert IMAGE_RE.findall(_text()), "how-to-use.md should show screenshots"


def test_every_referenced_image_exists() -> None:
    missing = [ref for ref in IMAGE_RE.findall(_text()) if not (DOCS / ref).is_file()]
    assert missing == []


def test_no_email_shaped_strings() -> None:
    assert EMAIL_RE.findall(_text()) == []


def test_no_private_host_name() -> None:
    assert ("3d" + "mkf") not in _text().casefold()


def test_no_home_directory_paths() -> None:
    assert ("/" + "Users/") not in _text()
