"""Offline fallback AI supplier that writes prompts to disk for manual answers."""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path

from recipeinator.plugins.base import NeedsManualStep

_PROMPT_FILE_RE = re.compile(r"^([0-9]{4,})\.md$")


class PromptFile:
    """AI supplier that writes numbered Markdown prompt files and raises NeedsManualStep."""

    name: str = "prompt_file"

    def __init__(self, out_dir: Path) -> None:
        self._out_dir = Path(out_dir)

    def available(self) -> bool:
        return True

    def complete(self, prompt: str, *, images: Sequence[Path] = ()) -> str:
        prompts_dir = self._out_dir / "prompts"
        prompts_dir.mkdir(parents=True, exist_ok=True)

        highest = 0
        for entry in prompts_dir.iterdir():
            if not entry.is_file():
                continue
            match = _PROMPT_FILE_RE.fullmatch(entry.name)
            if match is not None:
                highest = max(highest, int(match.group(1)))

        next_num = highest + 1

        image_list = list(images)
        if image_list:
            image_lines = "".join(f"- {image}\n" for image in image_list)
            content = f"{prompt.rstrip('\r\n')}\n\n## Images\n\n{image_lines}"
        else:
            content = prompt

        while True:
            path = prompts_dir / f"{next_num:04d}.md"
            try:
                with path.open("x", encoding="utf-8") as fh:
                    fh.write(content)
                break
            except FileExistsError:
                next_num += 1

        raise NeedsManualStep(path)
