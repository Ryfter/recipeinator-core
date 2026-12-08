"""How recipe titles are alphabetized: punctuation and case are ignored."""

from __future__ import annotations

import re

_JOINED = re.compile("['\u2018\u2019`\u00b4.]")
_OTHER = re.compile(r"[\W_]+")


def title_key(title: str) -> str:
    """'"Mo's" Clam Chowder' sorts as 'mos clam chowder'."""
    folded = str(title or "").casefold()
    return _OTHER.sub(" ", _JOINED.sub("", folded)).strip() or folded
