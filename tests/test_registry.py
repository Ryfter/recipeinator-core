from __future__ import annotations

import importlib
import logging
import pkgutil
import sys
from collections.abc import Sequence
from pathlib import Path
from types import ModuleType

import pytest

from recipeinator.plugins.base import AiSupplier, Converter, NeedsManualStep
from recipeinator.plugins.registry import Registry, discover


class FakeConverter:
    def __init__(
        self,
        name: str = "conv",
        extensions: tuple[str, ...] = (".docx",),
        *,
        is_available: bool = True,
        raise_on_available: bool = False,
    ) -> None:
        self.name = name
        self.extensions = extensions
        self.is_available = is_available
        self.raise_on_available = raise_on_available
        self.available_calls = 0

    def available(self) -> bool:
        self.available_calls += 1
        if self.raise_on_available:
            raise RuntimeError("boom")
        return self.is_available

    def convert(self, path: Path) -> str:
        return f"{self.name}:{path.name}"


class FakeAi:
    def __init__(self, name: str = "ai", *, is_available: bool = True) -> None:
        self.name = name
        self.is_available = is_available
        self.available_calls = 0

    def available(self) -> bool:
        self.available_calls += 1
        return self.is_available

    def complete(self, prompt: str, *, images: Sequence[Path] = ()) -> str:
        return f"{self.name}:{prompt}"


class BothPlugin(FakeConverter, FakeAi):
    def __init__(self, name: str = "both") -> None:
        FakeConverter.__init__(self, name=name)


def test_converters_order_and_extension_normalization():
    reg = Registry()
    first = FakeConverter("first", (".DOCX",))
    second = FakeConverter("second", (".docx",))
    reg.register(first)
    reg.register(second)

    # Registration must not mutate the plugin's extensions tuple
    assert first.extensions == (".DOCX",)

    expected = [first, second]
    assert reg.converters_for(".docx") == expected
    assert reg.converters_for(".DOCX") == expected
    assert reg.converters_for("docx") == expected
    assert reg.converters_for("  DOCX  ") == expected
    assert reg.converters_for(".unknown") == []


def test_converter_availability_filtering_and_no_caching(caplog):
    reg = Registry()
    ok = FakeConverter("ok", (".docx",), is_available=True)
    off = FakeConverter("off", (".docx",), is_available=False)
    broken = FakeConverter("broken-conv", (".docx",), raise_on_available=True)

    reg.register(ok)
    reg.register(off)
    reg.register(broken)

    # register() must never call available()
    assert ok.available_calls == 0
    assert off.available_calls == 0
    assert broken.available_calls == 0

    with caplog.at_level(logging.WARNING, logger="recipeinator.plugins"):
        result = reg.converters_for(".docx")

    assert result == [ok]
    assert "broken-conv" in caplog.text

    # No caching: flipping availability changes subsequent lookup
    off.is_available = True
    assert reg.converters_for(".docx") == [ok, off]
    assert ok.available_calls == 2
    assert off.available_calls == 2


def test_duplicate_name_raises_across_kinds():
    reg = Registry()
    conv = FakeConverter("shared", (".docx",))
    reg.register(conv)

    with pytest.raises(ValueError):
        reg.register(FakeConverter("shared", (".pdf",)))

    with pytest.raises(ValueError):
        reg.register(FakeAi("shared"))

    # Duplicate converter was not added for .pdf
    assert reg.converters_for(".pdf") == []

    ai_plugin = FakeAi("openai")
    reg.register(ai_plugin)
    with pytest.raises(ValueError):
        reg.register(FakeConverter("openai", (".txt",)))


def test_register_validation_errors():
    reg = Registry()

    with pytest.raises(TypeError):
        reg.register(object())

    with pytest.raises(TypeError):
        reg.register(BothPlugin())

    with pytest.raises(ValueError):
        reg.register(FakeConverter("", (".docx",)))

    with pytest.raises(ValueError):
        reg.register(FakeConverter("   ", (".docx",)))

    with pytest.raises(ValueError):
        reg.register(FakeConverter("empty-ext", ()))

    with pytest.raises(ValueError):
        reg.register(FakeConverter("no-dot", ("docx",)))


def test_ai_lookup_and_errors():
    reg = Registry()
    conv = FakeConverter("docx-conv", (".docx",))
    ai1 = FakeAi("claude", is_available=False)
    ai2 = FakeAi("local", is_available=True)
    reg.register(conv)
    reg.register(ai1)
    reg.register(ai2)

    assert isinstance(conv, Converter)
    assert isinstance(ai1, AiSupplier)

    # ai() returns supplier regardless of available() and does not call available()
    assert reg.ai("claude") is ai1
    assert ai1.available_calls == 0

    with pytest.raises(KeyError) as exc_info:
        reg.ai("missing")
    assert "claude" in str(exc_info.value)
    assert "local" in str(exc_info.value)

    # Converter name raises KeyError listing known AI names
    with pytest.raises(KeyError) as exc_info:
        reg.ai("docx-conv")
    assert "claude" in str(exc_info.value)
    assert "local" in str(exc_info.value)


def test_needs_manual_step():
    p = Path("prompts/step1.md")
    err = NeedsManualStep(p)
    assert err.prompt_path == p
    assert str(err) == f"manual AI step needed: answer the prompt in {p}"

    err_from_str = NeedsManualStep("prompts/step2.md")  # type: ignore[arg-type]
    assert err_from_str.prompt_path == Path("prompts/step2.md")


def test_discover_loads_extra_dir_in_order_and_ignores_underscore(tmp_path):
    (tmp_path / "_helper.py").write_text(
        """
from pathlib import Path

class HelperConv:
    name = "helper"
    extensions = (".docx",)
    def available(self) -> bool: return True
    def convert(self, path: Path) -> str: return "helper"

PLUGINS = [HelperConv()]
""",
        encoding="utf-8",
    )

    (tmp_path / "b_second.py").write_text(
        """
from dataclasses import dataclass
from pathlib import Path

@dataclass
class SecondConv:
    name: str = "second"
    extensions: tuple[str, ...] = (".docx",)
    def available(self) -> bool: return True
    def convert(self, path: Path) -> str: return "second"

PLUGINS = [SecondConv()]
""",
        encoding="utf-8",
    )

    (tmp_path / "a_first.py").write_text(
        """
from pathlib import Path

class FirstConv:
    name = "first"
    extensions = (".docx",)
    def available(self) -> bool: return True
    def convert(self, path: Path) -> str: return "first"

PLUGINS = [FirstConv()]
""",
        encoding="utf-8",
    )

    # Non-recursive: nested .py should be ignored
    sub = tmp_path / "nested"
    sub.mkdir()
    (sub / "c_nested.py").write_text(
        """
from pathlib import Path

class NestedConv:
    name = "nested"
    extensions = (".docx",)
    def available(self) -> bool: return True
    def convert(self, path: Path) -> str: return "nested"

PLUGINS = [NestedConv()]
""",
        encoding="utf-8",
    )

    reg = discover(tmp_path)
    names = [c.name for c in reg.converters_for(".docx")]
    # Built-in converters (e.g. markitdown) also claim .docx and come first.
    assert names[-2:] == ["first", "second"]
    assert "nested" not in names


def test_discover_skips_broken_files_and_logs_warnings(tmp_path, caplog):
    (tmp_path / "bad_syntax.py").write_text("def broken(:\n", encoding="utf-8")
    (tmp_path / "bad_import.py").write_text(
        "raise RuntimeError('import failure')\n", encoding="utf-8"
    )
    (tmp_path / "no_plugins.py").write_text("VALUE = 42\n", encoding="utf-8")
    (tmp_path / "bad_plugins_type.py").write_text("PLUGINS = 123\n", encoding="utf-8")
    (tmp_path / "good_and_bad_items.py").write_text(
        """
from pathlib import Path

class GoodConv:
    name = "good"
    extensions = (".fakeext",)
    def available(self) -> bool: return True
    def convert(self, path: Path) -> str: return "good"

PLUGINS = [object(), GoodConv()]
""",
        encoding="utf-8",
    )

    with caplog.at_level(logging.WARNING, logger="recipeinator.plugins"):
        reg = discover(tmp_path)

    assert [c.name for c in reg.converters_for(".fakeext")] == ["good"]
    assert "bad_syntax.py" in caplog.text
    assert "bad_import.py" in caplog.text
    assert "no_plugins.py" in caplog.text
    assert "bad_plugins_type.py" in caplog.text
    assert "good_and_bad_items.py" in caplog.text

    # Failed modules must be removed from sys.modules
    assert "recipeinator_extra_plugin_bad_syntax" not in sys.modules
    assert "recipeinator_extra_plugin_bad_import" not in sys.modules


def test_discover_no_extra_dir_and_missing_dir(tmp_path, caplog):
    reg_default = discover()
    assert isinstance(reg_default, Registry)

    missing = tmp_path / "missing"
    with caplog.at_level(logging.WARNING, logger="recipeinator.plugins"):
        reg_missing = discover(missing)

    assert isinstance(reg_missing, Registry)
    assert str(missing) in caplog.text


def test_discover_builtins_before_extra_and_silent_without_plugins(
    tmp_path, monkeypatch, caplog
):
    fake_mods: dict[str, ModuleType] = {}

    mod_a = ModuleType("recipeinator.plugins.converters.alpha")
    mod_a.PLUGINS = [FakeConverter("shared-name", (".md",))]  # type: ignore[attr-defined]
    fake_mods[mod_a.__name__] = mod_a

    mod_no_plugins = ModuleType("recipeinator.plugins.converters.no_plugins")
    fake_mods[mod_no_plugins.__name__] = mod_no_plugins

    mod_z = ModuleType("recipeinator.plugins.converters.zeta")
    mod_z.PLUGINS = [FakeConverter("zeta-conv", (".md",))]  # type: ignore[attr-defined]
    fake_mods[mod_z.__name__] = mod_z

    real_import_module = importlib.import_module

    def fake_iter_modules(_path):
        return [
            pkgutil.ModuleInfo(None, "zeta", False),
            pkgutil.ModuleInfo(None, "_private", False),
            pkgutil.ModuleInfo(None, "no_plugins", False),
            pkgutil.ModuleInfo(None, "alpha", False),
            pkgutil.ModuleInfo(None, "broken_builtin", False),
        ]

    def fake_import_module(name: str, package: str | None = None):
        if name == "recipeinator.plugins.converters.broken_builtin":
            raise ImportError("missing optional dep")
        if name in fake_mods:
            return fake_mods[name]
        return real_import_module(name, package)

    monkeypatch.setattr(pkgutil, "iter_modules", fake_iter_modules)
    monkeypatch.setattr(importlib, "import_module", fake_import_module)

    (tmp_path / "extra.py").write_text(
        """
from pathlib import Path

class DupConv:
    name = "shared-name"
    extensions = (".md",)
    def available(self) -> bool: return True
    def convert(self, path: Path) -> str: return "dup"

class ExtraConv:
    name = "extra-conv"
    extensions = (".md",)
    def available(self) -> bool: return True
    def convert(self, path: Path) -> str: return "extra"

PLUGINS = [DupConv(), ExtraConv()]
""",
        encoding="utf-8",
    )

    with caplog.at_level(logging.WARNING, logger="recipeinator.plugins"):
        reg = discover(tmp_path)

    # Built-ins in sorted order, then extra-dir; duplicate from extra skipped
    assert [c.name for c in reg.converters_for(".md")] == [
        "shared-name",
        "zeta-conv",
        "extra-conv",
    ]
    assert "broken_builtin" in caplog.text
    assert "extra.py" in caplog.text
    # Built-in without PLUGINS is skipped silently
    assert "no_plugins" not in caplog.text
