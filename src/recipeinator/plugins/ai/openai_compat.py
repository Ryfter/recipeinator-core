"""OpenAI-compatible chat-completions AI supplier plugin."""

from __future__ import annotations

import base64
import os
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import httpx

TIMEOUT_SECONDS: float = float(os.environ.get("RECIPEINATOR_AI_TIMEOUT", "120"))

_IMAGE_MIME_TYPES: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".heic": "image/heic",
    ".webp": "image/webp",
    ".gif": "image/gif",
}


class OpenAICompat:
    """AI supplier for OpenAI-compatible chat-completions endpoints."""

    name: str = "openai_compat"
    # Set for models on this computer or network: "thinking" can take minutes and adds nothing to copying a recipe.
    no_thinking: bool = False

    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str | None = None, timeout: float | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = base_url
        self.timeout = TIMEOUT_SECONDS if timeout is None else timeout
        self.model = model
        self._api_key = api_key
        self._transport = transport

    def __repr__(self) -> str:
        return (
            f"{type(self).__name__}("
            f"base_url={self.base_url!r}, model={self.model!r})"
        )

    def available(self) -> bool:
        return bool(self.base_url.strip())

    def complete(self, prompt: str, *, images: Sequence[Path] = ()) -> str:
        if not self.available():
            raise RuntimeError("openai_compat: base_url is empty")

        image_list = list(images)
        content: str | list[dict[str, Any]]
        if not image_list:
            content = prompt
        else:
            parts: list[dict[str, Any]] = [{"type": "text", "text": prompt}]
            for image in image_list:
                img_path = Path(image)
                suffix = img_path.suffix.lower()
                mime = _IMAGE_MIME_TYPES.get(suffix)
                if mime is None:
                    raise ValueError(
                        f"openai_compat: unsupported image suffix {img_path.suffix!r}"
                    )
                encoded = base64.b64encode(img_path.read_bytes()).decode("ascii")
                parts.append(
                    {
                        "type": "image_url",
                        "image_url": {"url": f"data:{mime};base64,{encoded}"},
                    }
                )
            content = parts

        message = self._send({"model": self.model, "messages": [{"role": "user", "content": content}]})
        reply = message.get("content")
        if not isinstance(reply, str):
            raise RuntimeError("openai_compat: malformed response")
        return reply

    def chat(self, messages: Sequence[dict[str, Any]], tools: Sequence[dict[str, Any]]) -> dict[str, Any]:
        """One turn with tools; returns the model's message, which may ask for tool calls."""
        if not self.available():
            raise RuntimeError("openai_compat: base_url is empty")
        return self._send({"model": self.model, "messages": list(messages), "tools": list(tools)})

    def _send(self, payload: dict[str, Any]) -> dict[str, Any]:
        url = self.base_url.strip().rstrip("/") + "/chat/completions"
        if self.no_thinking:
            payload["reasoning_effort"] = "none"

        headers: dict[str, str] = {}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"

        try:
            with httpx.Client(
                transport=self._transport,
                timeout=getattr(self, 'timeout', TIMEOUT_SECONDS),
            ) as client:
                response = client.post(url, json=payload, headers=headers)
                if response.status_code == 400 and payload.pop("reasoning_effort", None):
                    response = client.post(url, json=payload, headers=headers)
        except httpx.HTTPError as exc:
            raise RuntimeError(
                f"openai_compat: request failed: {type(exc).__name__}"
            ) from exc

        if not (200 <= response.status_code < 300):
            body = response.text
            if self._api_key:
                body = body.replace(self._api_key, "***")
            snippet = body[:200]
            raise RuntimeError(
                f"openai_compat: HTTP {response.status_code}: {snippet}"
            )

        try:
            data = response.json()
        except ValueError as exc:
            raise RuntimeError("openai_compat: malformed response") from exc

        if not isinstance(data, dict):
            raise RuntimeError("openai_compat: malformed response")
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            raise RuntimeError("openai_compat: malformed response")
        first = choices[0]
        if not isinstance(first, dict):
            raise RuntimeError("openai_compat: malformed response")
        message = first.get("message")
        if not isinstance(message, dict):
            raise RuntimeError("openai_compat: malformed response")
        return message
