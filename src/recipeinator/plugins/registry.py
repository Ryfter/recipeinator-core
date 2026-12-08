"""Plugin registry and discovery."""

from __future__ import annotations

import importlib
import importlib.util
import logging
import pkgutil
import sys
from pathlib import Path
from types import ModuleType

from recipeinator.plugins.base import AiSupplier, Converter

logger = logging.getLogger("recipeinator.plugins")


class Registry:
    """Stores converter and AI supplier plugins."""

    def __init__(self) -> None:
        self._names: set[str] = set()
        self._converters_by_ext: dict[str, list[Converter]] = {}
        self._ai: dict[str, AiSupplier] = {}

    def register(self, plugin: object) -> None:
        is_converter = isinstance(plugin, Converter)
        is_ai = isinstance(plugin, AiSupplier)
        if is_converter and is_ai:
            raise TypeError("Plugin matches both Converter and AiSupplier protocols")
        if not is_converter and not is_ai:
            raise TypeError("Plugin must implement Converter or AiSupplier protocol")

        name = plugin.name
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Plugin name must be a non-empty string")
        if name in self._names:
            raise ValueError(f"Plugin name {name!r} is already registered")

        if is_converter:
            raw_extensions = plugin.extensions
            if isinstance(raw_extensions, str):
                raise ValueError(
                    f"Converter {name!r} extensions must be a tuple of strings, not str"
                )
            try:
                ext_tuple = tuple(raw_extensions)
            except TypeError as exc:
                raise ValueError(
                    f"Converter {name!r} extensions must be a tuple of strings"
                ) from exc
            if not ext_tuple:
                raise ValueError(
                    f"Converter {name!r} must declare at least one extension"
                )

            normalized_exts: list[str] = []
            for ext in ext_tuple:
                if not isinstance(ext, str) or not ext.startswith("."):
                    raise ValueError(
                        f"Converter {name!r} extension {ext!r} must start with '.'"
                    )
                lowered = ext.lower()
                if lowered not in normalized_exts:
                    normalized_exts.append(lowered)

            self._names.add(name)
            for ext in normalized_exts:
                self._converters_by_ext.setdefault(ext, []).append(plugin)
        else:
            self._names.add(name)
            self._ai[name] = plugin

    def converters_for(self, ext: str) -> list[Converter]:
        normalized = ext.strip().lower()
        if not normalized:
            return []
        if not normalized.startswith("."):
            normalized = f".{normalized}"

        available: list[Converter] = []
        for converter in self._converters_by_ext.get(normalized, ()):
            try:
                is_available = bool(converter.available())
            except Exception as exc:
                logger.warning(
                    "Converter %r failed availability check: %s",
                    converter.name,
                    exc,
                )
                continue
            if is_available:
                available.append(converter)
        return available

    def ai(self, name: str) -> AiSupplier:
        if name in self._ai:
            return self._ai[name]
        known = ", ".join(sorted(self._ai)) if self._ai else "(none)"
        raise KeyError(f"Unknown AI supplier {name!r}; known AI suppliers: {known}")


def _register_module_plugins(
    registry: Registry,
    module: ModuleType,
    source: str,
    *,
    warn_if_missing: bool,
) -> None:
    if not hasattr(module, "PLUGINS"):
        if warn_if_missing:
            logger.warning("Plugin file %s has no PLUGINS attribute", source)
        return

    plugins = getattr(module, "PLUGINS")
    if not isinstance(plugins, (list, tuple)):
        logger.warning(
            "Plugin source %s has PLUGINS of type %s (expected list or tuple); skipping",
            source,
            type(plugins).__name__,
        )
        return

    for plugin in plugins:
        try:
            registry.register(plugin)
        except Exception as exc:
            logger.warning("Skipping invalid plugin from %s: %s", source, exc)


def _discover_builtins(registry: Registry) -> None:
    pkg_name = "recipeinator.plugins.converters"
    try:
        pkg = importlib.import_module(pkg_name)
        module_names = sorted(
            info.name
            for info in pkgutil.iter_modules(pkg.__path__)
            if not info.name.startswith("_")
        )
    except Exception as exc:
        logger.warning(
            "Failed to enumerate built-in plugins in %s: %s", pkg_name, exc
        )
        return

    for mod_name in module_names:
        full_name = f"{pkg_name}.{mod_name}"
        try:
            module = importlib.import_module(full_name)
        except Exception as exc:
            logger.warning(
                "Failed to import built-in plugin module %s: %s", full_name, exc
            )
            continue
        _register_module_plugins(registry, module, full_name, warn_if_missing=False)


def _discover_extra_dir(registry: Registry, extra_dir: Path) -> None:
    try:
        extra_path = Path(extra_dir)
        is_dir = extra_path.is_dir()
    except Exception as exc:
        logger.warning("Invalid extra plugin directory %s: %s", extra_dir, exc)
        return

    if not is_dir:
        logger.warning("Extra plugin directory does not exist: %s", extra_path)
        return

    try:
        files = sorted(
            (
                p
                for p in extra_path.glob("*.py")
                if p.is_file() and not p.name.startswith("_")
            ),
            key=lambda p: p.name,
        )
    except Exception as exc:
        logger.warning(
            "Failed to scan extra plugin directory %s: %s", extra_path, exc
        )
        return

    for file in files:
        module_name = f"recipeinator_extra_plugin_{file.stem}"
        try:
            spec = importlib.util.spec_from_file_location(module_name, file)
            if spec is None or spec.loader is None:
                logger.warning("Could not load plugin spec for %s", file.name)
                continue
            module = importlib.util.module_from_spec(spec)
        except Exception as exc:
            logger.warning("Failed to prepare plugin file %s: %s", file.name, exc)
            continue

        sys.modules[module_name] = module
        try:
            spec.loader.exec_module(module)
        except Exception as exc:
            sys.modules.pop(module_name, None)
            logger.warning("Failed to import plugin file %s: %s", file.name, exc)
            continue

        _register_module_plugins(registry, module, file.name, warn_if_missing=True)


def discover(extra_dir: Path | None = None) -> Registry:
    """Discover built-in converter plugins and optional extra-directory plugins."""
    registry = Registry()
    _discover_builtins(registry)
    if extra_dir is not None:
        _discover_extra_dir(registry, extra_dir)
    return registry
