"""Built-in AI supplier plugins."""

from __future__ import annotations

from recipeinator.plugins.ai.openai_compat import OpenAICompat
from recipeinator.plugins.ai.prompt_file import PromptFile

__all__ = ["OpenAICompat", "PromptFile"]
