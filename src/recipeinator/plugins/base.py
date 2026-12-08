"""Plugin protocols and shared exceptions."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Protocol, runtime_checkable


@runtime_checkable
class Converter(Protocol):
    name: str
    extensions: tuple[str, ...]

    def available(self) -> bool: ...
    def convert(self, path: Path) -> str: ...


@runtime_checkable
class AiSupplier(Protocol):
    name: str

    def available(self) -> bool: ...
    def complete(self, prompt: str, *, images: Sequence[Path] = ()) -> str: ...


class NeedsManualStep(Exception):
    """Raised when an AI step requires the user to answer a prompt manually."""

    def __init__(self, prompt_path: Path) -> None:
        self.prompt_path = Path(prompt_path)
        super().__init__(
            f"manual AI step needed: answer the prompt in {self.prompt_path}"
        )
