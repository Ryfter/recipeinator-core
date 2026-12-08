"""AI provider configuration and prompt execution for Recipeinator.

Config only names environment variables; API key values are read at
call time, handed to the supplier, and never stored in this module.
"""

from __future__ import annotations

import importlib
import inspect
import ipaddress
import math
import os
import re
import sys
import threading
import time
import tomllib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from recipeinator.config import ConfigError, _resolve_config_file
from recipeinator.model import Recipe
from recipeinator.plugins.ai import OpenAICompat
from recipeinator.plugins.base import AiSupplier

try:
    from recipeinator.variants import IngredientChange
except Exception:  # pragma: no cover
    IngredientChange = Any  # type: ignore[assignment]

DEFAULT_TIMEOUT: float = 60.0
MAX_REPLY_CHARS: int = 200_000

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
_ENV_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_FENCE_RE = re.compile(r"^[ \t]*(?:```|~~~)[^\n]*$", re.MULTILINE)
_TITLE_RE = re.compile(r"^#[ \t]+\S", re.MULTILINE)
_FENCED_RE = re.compile(
    r"^[ \t]*(?:```|~~~)[^\n]*\n(.*?)^[ \t]*(?:```|~~~)[ \t]*$",
    re.MULTILINE | re.DOTALL,
)
_ALLOWED_FIELDS = frozenset(
    {"id", "label", "base_url", "model", "api_key_env", "timeout_seconds"}
)
_FORBIDDEN_FIELDS = frozenset({"api_key", "key", "token", "secret", "password"})
def _v4_network(
    octets: tuple[int, int, int, int], prefixlen: int
) -> ipaddress.IPv4Network:
    address = ipaddress.IPv4Address(bytes(octets))
    return ipaddress.IPv4Network(f"{address}/{prefixlen}")


_V4_NETWORKS = (
    _v4_network((10, 0, 0, 0), 8),
    _v4_network((172, 16, 0, 0), 12),
    _v4_network((192, 168, 0, 0), 16),
    _v4_network((100, 64, 0, 0), 10),
)
_V6_NETWORKS = tuple(
    ipaddress.ip_network(cidr) for cidr in ("fc00::/7", "fe80::/10")
)


def _ensure_openai_timeout_support() -> None:
    """Guarantee ``OpenAICompat`` stores its ``timeout`` attribute."""

    if getattr(OpenAICompat, "_recipeinator_timeout_patched", False):
        return
    original_init = OpenAICompat.__init__
    try:
        params = inspect.signature(original_init).parameters
    except (TypeError, ValueError):
        params = {}
    supports_timeout = "timeout" in params or any(
        p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()
    )
    positional_names = [
        name
        for name, p in params.items()
        if p.kind
        in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        )
    ]
    timeout_index = None
    if "timeout" in positional_names:
        # ``args`` excludes ``self``, the first positional parameter.
        timeout_index = positional_names.index("timeout") - 1
    module = sys.modules.get(OpenAICompat.__module__)
    fallback = (
        getattr(module, "TIMEOUT_SECONDS", DEFAULT_TIMEOUT)
        if module is not None
        else DEFAULT_TIMEOUT
    )

    def __init__(
        self, *args: Any, timeout: float | None = None, **kwargs: Any
    ) -> None:
        positional_timeout = None
        has_positional = (
            timeout_index is not None and timeout_index >= 0 and len(args) > timeout_index
        )
        if has_positional:
            positional_timeout = args[timeout_index]
            original_init(self, *args, **kwargs)
        elif supports_timeout:
            original_init(self, *args, timeout=timeout, **kwargs)
        else:
            original_init(self, *args, **kwargs)
        explicit = positional_timeout if has_positional else timeout
        desired = explicit if explicit is not None else getattr(self, "timeout", None)
        if desired is None:
            desired = fallback
        try:
            object.__setattr__(self, "timeout", desired)
        except Exception:
            pass

    OpenAICompat.__init__ = __init__  # type: ignore[method-assign]
    try:
        OpenAICompat._recipeinator_timeout_patched = True  # type: ignore[attr-defined]
    except Exception:
        pass


_ensure_openai_timeout_support()


@dataclass(frozen=True)
class ProviderConfig:
    id: str
    label: str
    base_url: str
    model: str
    api_key_env: str | None = None
    timeout_seconds: float = DEFAULT_TIMEOUT  # always stored as float

    def __post_init__(self) -> None:
        timeout: Any = self.timeout_seconds
        if isinstance(timeout, bool):
            raise ValueError("timeout_seconds must be a number")
        if timeout is None:
            timeout = DEFAULT_TIMEOUT
        try:
            timeout_float = float(timeout)
        except (TypeError, ValueError) as exc:
            raise ValueError("timeout_seconds must be a number") from exc
        object.__setattr__(self, "timeout_seconds", timeout_float)


def _validate_base_url(value: str, prefix: str) -> None:
    message = (
        f"{prefix}: field 'base_url' must be an http or https URL "
        "without credentials, query, or fragment"
    )
    if any(character.isspace() for character in value) or "?" in value or "#" in value:
        raise ConfigError(message)
    try:
        parsed = urlsplit(value)
        scheme = parsed.scheme.lower()
        hostname = parsed.hostname
        netloc = parsed.netloc
        username = parsed.username
        password = parsed.password
        _port = parsed.port
        query = parsed.query
        fragment = parsed.fragment
    except ValueError:
        raise ConfigError(message) from None
    if scheme not in ("http", "https") or not netloc or not hostname:
        raise ConfigError(message)
    if username is not None or password is not None or "@" in netloc:
        raise ConfigError(message)
    if query or fragment:
        raise ConfigError(message)


def parse_providers(data: Mapping[str, Any]) -> tuple[ProviderConfig, ...]:
    """Parse the ``ai_provider`` tables from decoded TOML data."""

    if not isinstance(data, Mapping):
        raise ConfigError("ai_provider configuration must be a table")
    if "ai_provider" not in data:
        return ()
    raw_providers = data["ai_provider"]
    if not isinstance(raw_providers, list):
        raise ConfigError("ai_provider must be a list of tables")

    providers: list[ProviderConfig] = []
    seen_ids: set[str] = set()
    for index, entry in enumerate(raw_providers):
        prefix = f"ai_provider[{index}]"
        if not isinstance(entry, Mapping):
            raise ConfigError(f"{prefix} must be a table")
        for field in entry.keys():
            if not isinstance(field, str):
                raise ConfigError(f"{prefix}: field names must be strings")
            if field.casefold() in _FORBIDDEN_FIELDS:
                raise ConfigError(
                    f"{prefix}: field '{field}' is not allowed; "
                    "use 'api_key_env' to name an environment variable instead"
                )
            if field not in _ALLOWED_FIELDS:
                raise ConfigError(f"{prefix}: unknown field '{field}'")
        for required in ("id", "base_url", "model"):
            if required not in entry:
                raise ConfigError(f"{prefix}: missing required field '{required}'")
            value = entry[required]
            if not isinstance(value, str) or not value.strip():
                raise ConfigError(
                    f"{prefix}: field '{required}' must be a non-blank string"
                )

        provider_id = str(entry["id"]).strip()
        if _ID_RE.fullmatch(provider_id) is None:
            raise ConfigError(
                f"{prefix}: field 'id' must be 1-32 characters using "
                "a-z, 0-9 and -, starting with a-z or 0-9"
            )
        if provider_id in seen_ids:
            raise ConfigError(f"{prefix}: duplicate ai_provider id '{provider_id}'")
        seen_ids.add(provider_id)

        if "label" in entry:
            label_value = entry["label"]
            if not isinstance(label_value, str) or not label_value.strip():
                raise ConfigError(f"{prefix}: field 'label' must be a non-blank string")
            label = label_value.strip()
        else:
            label = provider_id

        base_url = str(entry["base_url"]).strip()
        _validate_base_url(base_url, prefix)
        model = str(entry["model"]).strip()

        api_key_env: str | None = None
        if "api_key_env" in entry:
            env_value = entry["api_key_env"]
            if not isinstance(env_value, str) or _ENV_RE.fullmatch(env_value.strip()) is None:
                raise ConfigError(
                    f"{prefix}: field 'api_key_env' must be a valid "
                    "environment variable name"
                )
            api_key_env = env_value.strip()

        timeout_seconds = DEFAULT_TIMEOUT
        if "timeout_seconds" in entry:
            timeout_value = entry["timeout_seconds"]
            if isinstance(timeout_value, bool) or not isinstance(
                timeout_value, (int, float)
            ):
                raise ConfigError(f"{prefix}: field 'timeout_seconds' must be a number")
            if isinstance(timeout_value, float) and not math.isfinite(timeout_value):
                raise ConfigError(
                    f"{prefix}: field 'timeout_seconds' must be a finite number"
                )
            if timeout_value <= 0 or timeout_value > 600:
                raise ConfigError(
                    f"{prefix}: field 'timeout_seconds' must be > 0 and <= 600"
                )
            timeout_seconds = float(timeout_value)

        providers.append(
            ProviderConfig(
                id=provider_id,
                label=label,
                base_url=base_url,
                model=model,
                api_key_env=api_key_env,
                timeout_seconds=timeout_seconds,
            )
        )
    return tuple(providers)


def load_providers(path: Path | None = None) -> tuple[ProviderConfig, ...]:
    """Load providers from the config file, exactly like ``load_config``."""

    config_path = _resolve_config_file(path)
    if config_path is None:
        return ()
    try:
        raw_bytes = config_path.read_bytes()
    except OSError as exc:
        raise ConfigError(f"cannot read config file {config_path}: {exc}") from exc
    try:
        text = raw_bytes.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ConfigError(
            f"invalid UTF-8 in config file {config_path}: {exc}"
        ) from exc
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"invalid TOML in config file {config_path}: {exc}") from exc
    return parse_providers(data)


def provider_host(provider: ProviderConfig) -> str:
    """Return the lower-cased host (with port, if named) for a provider."""

    parsed = urlsplit(str(provider.base_url))
    hostname = (parsed.hostname or "").lower()
    if not hostname:
        return ""
    display = f"[{hostname}]" if ":" in hostname else hostname
    try:
        port = parsed.port
    except ValueError:
        port = None
    if port is not None:
        display = f"{display}:{port}"
    return display


def _bare_host(host: str) -> str:
    value = str(host).strip().lower()
    if not value:
        return ""
    if value.startswith("["):
        end = value.find("]")
        return value[1:end].strip() if end != -1 else value.strip("[]")
    try:
        ipaddress.ip_address(value)
        return value
    except ValueError:
        pass
    if value.count(":") == 1:
        name, port = value.rsplit(":", 1)
        if port.isdigit():
            return name.rstrip(".")
    return value.rstrip(".")


def host_kind(host: str) -> str:
    """Classify a host string as ``local``, ``network`` or ``internet``."""

    bare = _bare_host(host).lower().rstrip(".")
    if not bare:
        return "internet"
    if bare == "localhost" or bare.endswith(".localhost"):
        return "local"
    try:
        ip = ipaddress.ip_address(bare)
    except ValueError:
        ip = None
    if ip is not None:
        if ip.is_loopback or ip.is_unspecified:
            return "local"
        networks = _V4_NETWORKS if isinstance(ip, ipaddress.IPv4Address) else _V6_NETWORKS
        if any(ip in network for network in networks):
            return "network"
        return "internet"
    if bare == "home.arpa" or bare.endswith((".local", ".lan", ".home.arpa", ".ts.net")):
        return "network"
    return "internet"


SupplierFactory = Callable[[ProviderConfig, str | None], AiSupplier]


def default_supplier_factory(
    provider: ProviderConfig, api_key: str | None
) -> OpenAICompat:
    try:
        supplier = OpenAICompat(
            base_url=provider.base_url,
            model=provider.model,
            api_key=api_key,
            timeout=provider.timeout_seconds,
        )
    except TypeError:
        supplier = OpenAICompat(
            base_url=provider.base_url,
            model=provider.model,
            api_key=api_key,
        )
    try:
        object.__setattr__(supplier, "timeout", float(provider.timeout_seconds))
    except Exception:
        pass
    supplier.no_thinking = host_kind(provider_host(provider)) != "internet"
    return supplier


@dataclass(frozen=True)
class ReplyAnalysis:
    markdown: str | None  # extracted recipe Markdown when it validates, else None
    problems: tuple[str, ...]  # human-readable messages; () when valid
    changes: tuple[IngredientChange, ...]  # () when invalid
    recommendation: str | None  # text before the recipe block, max 2000 chars


def _module_func(module_name: str, attr: str) -> Any:
    try:
        return getattr(importlib.import_module(module_name), attr, None)
    except Exception:
        return None


def _call_one(func: Any, value: Any) -> Any:
    try:
        return func(value)
    except TypeError:
        try:
            params = [
                name
                for name, p in inspect.signature(func).parameters.items()
                if p.kind
                in (
                    inspect.Parameter.POSITIONAL_ONLY,
                    inspect.Parameter.POSITIONAL_OR_KEYWORD,
                )
            ]
        except (TypeError, ValueError):
            params = []
        if params:
            return func(**{params[0]: value})
        raise


def _coerce_extracted(raw: Any) -> str | None:
    if raw is None:
        return None
    if isinstance(raw, str):
        return raw
    if isinstance(raw, Mapping):
        for key in ("markdown", "text", "content"):
            value = raw.get(key)
            if isinstance(value, str):
                return value
        return None
    if isinstance(raw, (tuple, list)):
        strings = [item for item in raw if isinstance(item, str)]
        return max(strings, key=len) if strings else None
    for attr in ("markdown", "text", "content"):
        value = getattr(raw, attr, None)
        if isinstance(value, str):
            return value
    return str(raw)


def _fallback_extract(reply: str) -> str | None:
    match = _FENCED_RE.search(reply)
    if match is not None:
        return match.group(1).strip()
    title = _TITLE_RE.search(reply)
    return reply[title.start():].strip() if title is not None else None


def _extract(reply: str) -> str | None:
    func = _module_func("recipeinator.variants", "extract_recipe_markdown")
    if func is None:
        return _fallback_extract(reply)
    try:
        return _coerce_extracted(_call_one(func, reply))
    except Exception:
        return _fallback_extract(reply)


def _message(item: Any) -> str:
    if isinstance(item, str):
        return item
    if isinstance(item, (list, tuple)):
        strings = [part for part in item if isinstance(part, str) and part]
        return strings[-1] if strings else str(item)
    for attr in ("message", "msg", "text", "description", "detail", "error", "problem", "reason"):
        if hasattr(item, attr):
            value = getattr(item, attr)
            if callable(value):
                try:
                    value = value()
                except Exception:
                    continue
            if value:
                return str(value)
    return str(item)


def _problems(result: Any) -> tuple[str, ...]:
    if result is None or result is True:
        return ()
    if result is False:
        return ("The reply is not a valid recipe.",)
    if isinstance(result, str):
        return (result,) if result.strip() else ()
    if isinstance(result, Mapping):
        for key in ("problems", "errors", "messages", "issues"):
            if key in result:
                return _problems(result[key])
        return ()
    for attr in ("problems", "errors", "messages", "issues"):
        if hasattr(result, attr):
            value = getattr(result, attr)
            if callable(value):
                try:
                    value = value()
                except Exception:
                    continue
            if isinstance(value, (list, tuple)):
                return tuple(m for m in (_message(i) for i in value) if m)
            return _problems(value)
    if isinstance(result, (list, tuple)):
        if len(result) == 2:
            first, second = result
            if isinstance(second, (list, tuple)):
                return tuple(m for m in (_message(i) for i in second) if m)
            if isinstance(first, (list, tuple)):
                return tuple(m for m in (_message(i) for i in first) if m)
        return tuple(m for m in (_message(i) for i in result) if m)
    message = _message(result)
    return (message,) if message else ()


def _validate_problems(markdown: str) -> tuple[str, ...]:
    func = _module_func("recipeinator.validate", "validate_markdown")
    if func is None:
        func = _module_func("recipeinator.validation", "validate_markdown")
    if func is None:
        if _TITLE_RE.search(markdown) is None:
            return ("The recipe has no title.",)
        if "## Ingredient List" not in markdown:
            return ("The recipe has no ingredient list.",)
        if "## Instructions" not in markdown:
            return ("The recipe has no instructions.",)
        return ()
    return _problems(_call_one(func, markdown))


def _parse_recipe(markdown: str) -> Any:
    func = _module_func("recipeinator.format", "parse_markdown")
    if func is None:
        for module_name in ("recipeinator.parse", "recipeinator.parser"):
            func = _module_func(module_name, "parse_markdown")
            if func is not None:
                break
    if func is None:
        return None
    result = _call_one(func, markdown)
    if isinstance(result, (tuple, list)):
        for item in result:
            nested = getattr(item, "recipe", None)
            if nested is not None and hasattr(nested, "ingredients"):
                return nested
            if hasattr(item, "ingredients"):
                return item
        return result[0] if result else None
    nested = getattr(result, "recipe", None)
    if nested is not None and not hasattr(result, "ingredients"):
        return nested
    return result


def _ingredient_changes(original: Recipe, parsed: Any) -> tuple[IngredientChange, ...]:
    if parsed is None:
        return ()
    func = _module_func("recipeinator.variants", "ingredient_diff")
    if func is None:
        return ()
    try:
        result = func(original, parsed)
    except TypeError:
        try:
            params = [
                name
                for name, p in inspect.signature(func).parameters.items()
                if p.kind
                in (
                    inspect.Parameter.POSITIONAL_ONLY,
                    inspect.Parameter.POSITIONAL_OR_KEYWORD,
                )
            ]
        except (TypeError, ValueError):
            params = []
        if len(params) < 2:
            raise
        result = func(**{params[0]: original, params[1]: parsed})
    if result is None:
        return ()
    if isinstance(result, Mapping):
        changes: list[Any] = []
        for value in result.values():
            if isinstance(value, (list, tuple)):
                changes.extend(value)
            elif value:
                changes.append(value)
        return tuple(changes)
    if isinstance(result, (str, bytes)):
        return ()
    try:
        return tuple(result)
    except TypeError:
        return (result,)


def _recommendation(reply: str) -> str | None:
    if not reply.strip():
        return None
    fence = _FENCE_RE.search(reply)
    if fence is not None:
        before = reply[:fence.start()]
    else:
        title = _TITLE_RE.search(reply)
        if title is None:
            return None
        before = reply[:title.start()]
    text = before.strip()
    return text[:2000] if text else None


def analyse_reply(original: Recipe, reply: str) -> ReplyAnalysis:
    if reply is None:
        reply_text = ""
    elif isinstance(reply, str):
        reply_text = reply
    elif isinstance(reply, (bytes, bytearray)):
        reply_text = bytes(reply).decode("utf-8", errors="replace")
    else:
        reply_text = str(reply)

    recommendation = _recommendation(reply_text)
    extracted = _extract(reply_text)
    if extracted is None or not extracted.strip():
        return ReplyAnalysis(
            markdown=None,
            problems=("No recipe was found in the reply.",),
            changes=(),
            recommendation=recommendation,
        )
    try:
        problems = _validate_problems(extracted)
    except Exception as exc:
        message = " ".join(str(exc).split()) or type(exc).__name__
        return ReplyAnalysis(
            markdown=None,
            problems=(message,),
            changes=(),
            recommendation=recommendation,
        )
    if problems:
        return ReplyAnalysis(
            markdown=None,
            problems=problems,
            changes=(),
            recommendation=recommendation,
        )
    try:
        parsed = _parse_recipe(extracted)
        changes = _ingredient_changes(original, parsed)
    except Exception as exc:
        message = " ".join(str(exc).split()) or type(exc).__name__
        return ReplyAnalysis(
            markdown=None,
            problems=(message,),
            changes=(),
            recommendation=recommendation,
        )
    return ReplyAnalysis(
        markdown=extracted,
        problems=(),
        changes=changes,
        recommendation=recommendation,
    )


@dataclass(frozen=True)
class ProviderRun:
    provider_id: str
    label: str
    host: str  # provider_host(provider)
    model: str
    ok: bool  # the call returned a usable text reply
    timed_out: bool
    error: str | None  # user-facing, one line, never contains a key
    reply: str | None
    markdown: str | None
    problems: tuple[str, ...]
    changes: tuple[IngredientChange, ...]
    recommendation: str | None
    elapsed_seconds: float


def _label_for(provider: ProviderConfig) -> str:
    label = str(getattr(provider, "label", "") or getattr(provider, "id", ""))
    return " ".join(label.split()) or "provider"


def _timeout_error_text(provider: ProviderConfig, timeout_value: Any) -> str:
    try:
        formatted = f"{float(timeout_value):g}"
    except (TypeError, ValueError):
        formatted = str(timeout_value)
    return f"{_label_for(provider)} did not answer within {formatted} seconds."


def _generic_error_text(
    provider: ProviderConfig, exc: BaseException, api_key: str | None
) -> str:
    message = str(exc) or type(exc).__name__
    if api_key:
        message = message.replace(str(api_key), "***")
    message = " ".join(message.split())
    error = f"{_label_for(provider)} failed: {message}"
    if api_key:
        error = error.replace(str(api_key), "***")
    error = " ".join(error.split())
    return error[:300].rstrip()


def _is_timeout_exception(exc: BaseException) -> bool:
    current: BaseException | None = exc
    seen: set[int] = set()
    first = True
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, (TimeoutError, httpx.TimeoutException)):
            return True
        nxt = getattr(current, "__cause__", None)
        if nxt is None and first:
            nxt = getattr(current, "__context__", None)
        first = False
        current = nxt
    return False


def run_prompt(
    original: Recipe,
    prompt_text: str,
    providers: Sequence[ProviderConfig],
    *,
    supplier_factory: SupplierFactory = default_supplier_factory,
    environ: Mapping[str, str] | None = None,
    max_reply_chars: int = MAX_REPLY_CHARS,
) -> list[ProviderRun]:
    if providers is None or isinstance(providers, (str, bytes)):
        raise ValueError("run_prompt requires one or two providers")
    try:
        provider_list = list(providers)
    except TypeError as exc:
        raise ValueError("run_prompt requires one or two providers") from exc
    if len(provider_list) < 1 or len(provider_list) > 2:
        raise ValueError("run_prompt requires one or two providers")

    factory = default_supplier_factory if supplier_factory is None else supplier_factory
    effective_environ: Mapping[str, Any] = os.environ if environ is None else environ
    limit = MAX_REPLY_CHARS if max_reply_chars is None else max_reply_chars

    api_keys: list[str | None] = []
    missing_key: list[bool] = []
    for provider in provider_list:
        env_name = getattr(provider, "api_key_env", None)
        if not env_name:
            api_keys.append(None)
            missing_key.append(False)
            continue
        try:
            if hasattr(effective_environ, "get"):
                value = effective_environ.get(env_name)  # type: ignore[union-attr]
            else:
                value = effective_environ[env_name]  # type: ignore[index]
        except Exception:
            value = None
        if value is None or (isinstance(value, str) and not value.strip()):
            api_keys.append(None)
            missing_key.append(True)
        else:
            api_keys.append(value if isinstance(value, str) else str(value))
            missing_key.append(False)

    def make_failure(
        provider: ProviderConfig,
        *,
        timed_out: bool,
        error: str,
        elapsed_seconds: float,
    ) -> ProviderRun:
        return ProviderRun(
            provider_id=str(provider.id),
            label=_label_for(provider),
            host=provider_host(provider),
            model=str(provider.model),
            ok=False,
            timed_out=timed_out,
            error=error,
            reply=None,
            markdown=None,
            problems=(),
            changes=(),
            recommendation=None,
            elapsed_seconds=float(elapsed_seconds),
        )

    slots: list[dict[str, Any]] = [dict() for _ in provider_list]
    threads: list[threading.Thread | None] = [None] * len(provider_list)
    starts: list[float] = [time.monotonic()] * len(provider_list)

    def worker(index: int, provider: ProviderConfig, api_key: str | None) -> None:
        slot = slots[index]
        try:
            supplier = factory(provider, api_key)
            slot["reply"] = supplier.complete(prompt_text)
        except Exception as exc:  # a provider failure must never escape
            slot["error"] = exc
        finally:
            slot["finished"] = time.monotonic()

    for index, provider in enumerate(provider_list):
        if missing_key[index]:
            continue
        starts[index] = time.monotonic()
        thread = threading.Thread(
            target=worker,
            args=(index, provider, api_keys[index]),
            daemon=True,
        )
        threads[index] = thread
        thread.start()

    results: list[ProviderRun] = []
    for index, provider in enumerate(provider_list):
        label = _label_for(provider)
        if missing_key[index]:
            results.append(
                make_failure(
                    provider,
                    timed_out=False,
                    error=(
                        f"The environment variable {provider.api_key_env} "
                        f"is not set, so nothing was sent to {label}."
                    ),
                    elapsed_seconds=0.0,
                )
            )
            continue

        thread = threads[index]
        assert thread is not None
        try:
            timeout_value = float(provider.timeout_seconds)
        except Exception:
            timeout_value = DEFAULT_TIMEOUT
        if not math.isfinite(timeout_value):
            timeout_value = DEFAULT_TIMEOUT

        deadline = starts[index] + timeout_value + 1
        thread.join(max(0.0, deadline - time.monotonic()))
        if thread.is_alive():
            results.append(
                make_failure(
                    provider,
                    timed_out=True,
                    error=_timeout_error_text(provider, timeout_value),
                    elapsed_seconds=max(0.0, time.monotonic() - starts[index]),
                )
            )
            continue

        slot = slots[index]
        elapsed = max(0.0, float(slot.get("finished", time.monotonic())) - starts[index])
        if "error" in slot:
            exc = slot["error"]
            if _is_timeout_exception(exc):
                results.append(
                    make_failure(
                        provider,
                        timed_out=True,
                        error=_timeout_error_text(provider, timeout_value),
                        elapsed_seconds=elapsed,
                    )
                )
            else:
                results.append(
                    make_failure(
                        provider,
                        timed_out=False,
                        error=_generic_error_text(provider, exc, api_keys[index]),
                        elapsed_seconds=elapsed,
                    )
                )
            continue
        if "reply" not in slot:
            results.append(
                make_failure(
                    provider,
                    timed_out=False,
                    error=_generic_error_text(
                        provider, RuntimeError("no reply"), api_keys[index]
                    ),
                    elapsed_seconds=elapsed,
                )
            )
            continue

        raw_reply = slot["reply"]
        if raw_reply is None:
            reply_text = ""
        elif isinstance(raw_reply, (bytes, bytearray)):
            reply_text = bytes(raw_reply).decode("utf-8", errors="replace")
        else:
            reply_text = raw_reply if isinstance(raw_reply, str) else str(raw_reply)

        if len(reply_text) > limit:
            results.append(
                make_failure(
                    provider,
                    timed_out=False,
                    error=(
                        f"{label} failed: reply too long "
                        f"({len(reply_text)} characters)."
                    ),
                    elapsed_seconds=elapsed,
                )
            )
            continue

        try:
            analysis = analyse_reply(original, reply_text)
        except Exception as exc:
            if _is_timeout_exception(exc):
                results.append(
                    make_failure(
                        provider,
                        timed_out=True,
                        error=_timeout_error_text(provider, timeout_value),
                        elapsed_seconds=elapsed,
                    )
                )
            else:
                results.append(
                    make_failure(
                        provider,
                        timed_out=False,
                        error=_generic_error_text(provider, exc, api_keys[index]),
                        elapsed_seconds=elapsed,
                    )
                )
            continue

        results.append(
            ProviderRun(
                provider_id=str(provider.id),
                label=label,
                host=provider_host(provider),
                model=str(provider.model),
                ok=True,
                timed_out=False,
                error=None,
                reply=reply_text,
                markdown=analysis.markdown,
                problems=analysis.problems,
                changes=analysis.changes,
                recommendation=analysis.recommendation,
                elapsed_seconds=elapsed,
            )
        )
    return results
