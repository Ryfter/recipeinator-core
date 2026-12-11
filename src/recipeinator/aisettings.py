"""AI models added from the Settings page.

They live in ``ai-providers.json`` beside the database, readable only by its owner, and not inside the database,
so backups and shared cookbooks never carry an API key. A saved key is handed to the rest of the app the same way
a configured one is: through an environment variable of this process.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx

from recipeinator.ai_providers import ProviderConfig, host_kind, parse_providers, provider_host
from recipeinator.config import ConfigError

FILENAME = "ai-providers.json"
TIMEOUT_SECONDS = 300.0  # local models can be slow to load


def _path(db_path: Path | str) -> Path:
    return Path(db_path).parent / FILENAME


def _read(db_path: Path | str) -> list[dict[str, str]]:
    try:
        data = json.loads(_path(db_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    return [entry for entry in data if isinstance(entry, dict)] if isinstance(data, list) else []


def _write(db_path: Path | str, entries: list[dict[str, str]]) -> None:
    target = _path(db_path)
    # mkstemp creates the file readable by its owner only.
    handle, temporary = tempfile.mkstemp(dir=target.parent, prefix=".ai-providers-")
    with os.fdopen(handle, "w", encoding="utf-8") as stream:
        json.dump(entries, stream, indent=2)
    os.replace(temporary, target)


def _key_env(provider_id: str) -> str:
    return f"RECIPEINATOR_SAVED_KEY_{provider_id.upper().replace('-', '_')}"


def _config(entry: Mapping[str, str]) -> ProviderConfig:
    table: dict[str, Any] = {name: entry.get(name, "") for name in ("id", "label", "base_url", "model")}
    table["timeout_seconds"] = TIMEOUT_SECONDS
    if entry.get("key"):
        table["api_key_env"] = _key_env(str(entry.get("id", "")))
    provider = parse_providers({"ai_provider": [table]})[0]
    if provider.api_key_env:
        os.environ[provider.api_key_env] = entry["key"]
    return provider


def saved(db_path: Path | str) -> list[ProviderConfig]:
    found = []
    for entry in _read(db_path):
        try:
            found.append(_config(entry))
        except (ConfigError, ValueError):
            continue
    return found


def add(db_path: Path | str, *, name: str, base_url: str, model: str, key: str, taken: Sequence[str] = ()) -> ProviderConfig:
    """Save a model. Raises ``ValueError`` with a sentence for the page when something is wrong."""
    name, base_url, model, key = (value.strip() for value in (name, base_url.rstrip("/"), model, key))
    if not base_url or not model:
        raise ValueError("Give both the address and the model name.")
    stem = re.sub(r"[^a-z0-9]+", "-", (name or model).lower()).strip("-")[:28] or "model"
    entries = _read(db_path)
    used = {*taken, *(entry.get("id") for entry in entries)}
    provider_id, number = stem, 2
    while provider_id in used:
        provider_id, number = f"{stem}-{number}", number + 1
    entry = {"id": provider_id, "label": name or model, "base_url": base_url, "model": model, "key": key}
    try:
        provider = _config(entry)
    except ConfigError:
        raise ValueError("The address must look like http://computer:port/v1 or https://service/api/v1.") from None
    if key and base_url.lower().startswith("http://") and host_kind(provider_host(provider)) == "internet":
        raise ValueError("Use an https address so the key is not sent in the open.")
    _write(db_path, [*entries, entry])
    return provider


def remove(db_path: Path | str, provider_id: str) -> None:
    os.environ.pop(_key_env(provider_id), None)
    _write(db_path, [entry for entry in _read(db_path) if entry.get("id") != provider_id])


def check(provider: ProviderConfig, transport: httpx.BaseTransport | None = None) -> str:
    """Ask the server which models it has, without sending it anything about the recipes."""
    key = os.environ.get(provider.api_key_env) if provider.api_key_env else None
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    try:
        with httpx.Client(transport=transport, timeout=15) as client:
            response = client.get(provider.base_url.rstrip("/") + "/models", headers=headers)
        if response.status_code in (401, 403):
            return "The server refused the key."
        response.raise_for_status()
        names = [str(item["id"]) for item in response.json()["data"]]
    except httpx.ConnectError:
        return "Nothing answered at that address."
    except (httpx.HTTPError, ValueError, KeyError, TypeError):
        return "The server answered, but not like an AI model server. Check that the address ends in /v1."
    if provider.model in names:
        return f"Connected. {provider.model} is there."
    return f"Connected, but there is no model called {provider.model}. It has: {', '.join(names[:12]) or 'none'}."


def answers(provider: ProviderConfig, transport: httpx.BaseTransport | None = None) -> bool:
    """Whether the model's server is up right now. A sleeping computer is given up on quickly."""
    key = os.environ.get(provider.api_key_env) if provider.api_key_env else None
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    try:
        with httpx.Client(transport=transport, timeout=httpx.Timeout(3.0, connect=1.5)) as client:
            return client.get(provider.base_url.rstrip("/") + "/models", headers=headers).is_success
    except httpx.HTTPError:
        return False


PROBE_CACHE_SECONDS: float = 60.0
_probe_cache: dict[str, tuple[float, bool]] = {}  # base_url -> (monotonic time, answered)


def clear_probe_cache() -> None:
    _probe_cache.clear()


def awake_map(
    providers: Sequence[ProviderConfig],
    *,
    now: Callable[[], float] = time.monotonic,
    probe: Callable[[ProviderConfig], bool] | None = None,
) -> dict[str, bool]:
    """provider.id -> whether it answers. Probes in parallel only providers whose address has no answer younger than
    PROBE_CACHE_SECONDS. Cloud providers are reported True without a request leaving from here."""
    check_one = probe or (lambda provider: answers(provider))  # looked up at call time so tests can replace it
    moment = now()
    result: dict[str, bool] = {}
    due: list[ProviderConfig] = []
    for provider in providers:
        if host_kind(provider_host(provider)) == "internet":
            result[provider.id] = True
            continue
        cached = _probe_cache.get(provider.base_url)
        if cached is not None and moment - cached[0] < PROBE_CACHE_SECONDS:
            result[provider.id] = cached[1]
        else:
            due.append(provider)
    if due:
        with ThreadPoolExecutor(max_workers=len(due)) as pool:
            answered = list(pool.map(check_one, due))
        for provider, ok in zip(due, answered):
            _probe_cache[provider.base_url] = (moment, ok)
            result[provider.id] = ok
    return result


def pick(providers: Sequence[ProviderConfig], preferred_id: str = "", **kw: Any) -> ProviderConfig | None:
    """The preferred provider if it is awake; else the first awake one in list order; else None."""
    if not providers:
        return None
    awake = awake_map(providers, **kw)
    preferred = next((p for p in providers if preferred_id and p.id == preferred_id and awake.get(p.id)), None)
    return preferred or next((p for p in providers if awake.get(p.id)), None)


def first_awake(providers: Sequence[ProviderConfig]) -> ProviderConfig | None:
    """The first model, in the order listed, whose computer answers."""
    return pick(providers)


class Providers(Sequence[ProviderConfig]):
    """Models from config.toml followed by saved ones, re-read on use so Settings changes apply at once."""

    def __init__(self, configured: Sequence[ProviderConfig], db_path: Path | str) -> None:
        self.configured = tuple(configured)
        self.db_path = db_path

    def _all(self) -> tuple[ProviderConfig, ...]:
        names = {provider.id for provider in self.configured}
        return self.configured + tuple(p for p in saved(self.db_path) if p.id not in names)

    def __getitem__(self, index: Any) -> Any:
        return self._all()[index]

    def __len__(self) -> int:
        return len(self._all())

    def __iter__(self) -> Iterator[ProviderConfig]:
        return iter(self._all())


class ById(Mapping[str, Any]):
    """Look a model up by id in a list that can change."""

    def __init__(self, providers: Sequence[Any]) -> None:
        self.providers = providers

    def __getitem__(self, provider_id: str) -> Any:
        for provider in self.providers:
            if provider.id == provider_id:
                return provider
        raise KeyError(provider_id)

    def __iter__(self) -> Iterator[str]:
        return (provider.id for provider in self.providers)

    def __len__(self) -> int:
        return len(self.providers)
