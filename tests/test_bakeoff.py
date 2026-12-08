"""Tests for tools/bakeoff.py."""

from __future__ import annotations

import importlib.util
import random
import sys
import time
from pathlib import Path
from types import ModuleType

import pytest

from recipeinator.plugins.registry import Registry

REPO = Path(__file__).resolve().parents[1]
BAKEOFF_PATH = REPO / "tools" / "bakeoff.py"
if not BAKEOFF_PATH.is_file():
    pytest.skip("tools/bakeoff.py is not present in exported Core", allow_module_level=True)

FULL_RECIPE = (
    "Simple Oat Porridge\n"
    "\n"
    "Ingredients:\n"
    "- 1 cup rolled oats\n"
    "- 2 cups water\n"
    "\n"
    "Directions:\n"
    "1. Bring water to a boil with SECRET_RECIPE_SENTINEL_42.\n"
    "2. Stir in oats and simmer for five minutes.\n"
)

PARTIAL_RECIPE = (
    "Quick Dressing\n"
    "\n"
    "Ingredients:\n"
    "- 2 tbsp olive oil\n"
    "- 1 tbsp vinegar with SECRET_PARTIAL_SENTINEL_99\n"
)


def _load_bakeoff() -> ModuleType:
    module_name = "bakeoff_under_test"
    spec = importlib.util.spec_from_file_location(
        module_name, REPO / "tools" / "bakeoff.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def bakeoff() -> ModuleType:
    return _load_bakeoff()


class ReadTextConverter:
    def __init__(
        self,
        name: str,
        extensions: tuple[str, ...] = (".txt",),
        *,
        is_available: bool = True,
        delay: float = 0.0,
    ) -> None:
        self.name = name
        self.extensions = extensions
        self._is_available = is_available
        self._delay = delay
        self.calls: list[Path] = []

    def available(self) -> bool:
        return self._is_available

    def convert(self, path: Path) -> str:
        self.calls.append(path)
        if self._delay > 0:
            time.sleep(self._delay)
        return path.read_text(encoding="utf-8")


class RaisingConverter:
    def __init__(
        self,
        name: str,
        exc: Exception,
        extensions: tuple[str, ...] = (".txt",),
    ) -> None:
        self.name = name
        self.extensions = extensions
        self._exc = exc
        self.calls: list[Path] = []

    def available(self) -> bool:
        return True

    def convert(self, path: Path) -> str:
        self.calls.append(path)
        raise self._exc


class ReturningValueConverter:
    def __init__(
        self,
        name: str,
        value: object,
        extensions: tuple[str, ...] = (".txt",),
    ) -> None:
        self.name = name
        self.extensions = extensions
        self._value = value

    def available(self) -> bool:
        return True

    def convert(self, path: Path) -> str:
        return self._value  # type: ignore[return-value]


class BrokenAvailabilityConverter:
    name = "broken_avail"
    extensions = (".txt",)

    def __init__(self) -> None:
        self.called = False

    def available(self) -> bool:
        raise RuntimeError("availability check boom")

    def convert(self, path: Path) -> str:
        self.called = True
        return FULL_RECIPE


def _snapshot_tree(root: Path) -> dict[str, bytes]:
    snap: dict[str, bytes] = {}
    for p in sorted(root.rglob("*")):
        if p.is_file() and not p.is_symlink():
            snap[p.relative_to(root).as_posix()] = p.read_bytes()
    return snap


def test_two_converters_full_and_partial_rows_and_types(
    bakeoff: ModuleType, tmp_path: Path
) -> None:
    (tmp_path / "full.txt").write_text(FULL_RECIPE, encoding="utf-8")
    (tmp_path / "partial.txt").write_text(PARTIAL_RECIPE, encoding="utf-8")
    before = _snapshot_tree(tmp_path)

    reg = Registry()
    good = ReadTextConverter("good_txt")
    bad = RaisingConverter("bad_txt", RuntimeError("cannot decode file"))
    reg.register(good)
    reg.register(bad)

    rows = bakeoff.run_bakeoff(tmp_path, reg, sample=10, seed=0)

    assert len(rows) == 4
    expected_keys = {
        "file",
        "converter",
        "seconds",
        "chars",
        "found_ingredients",
        "found_instructions",
        "error",
    }
    for row in rows:
        assert set(row.keys()) == expected_keys
        assert isinstance(row["file"], str)
        assert not Path(row["file"]).is_absolute()
        assert row["converter"] is None or isinstance(row["converter"], str)
        assert isinstance(row["seconds"], float)
        assert row["seconds"] >= 0.0
        assert isinstance(row["chars"], int)
        assert isinstance(row["found_ingredients"], bool)
        assert isinstance(row["found_instructions"], bool)
        assert isinstance(row["error"], str)

    assert [(r["file"], r["converter"]) for r in rows] == [
        ("full.txt", "good_txt"),
        ("full.txt", "bad_txt"),
        ("partial.txt", "good_txt"),
        ("partial.txt", "bad_txt"),
    ]

    full_good, full_bad, partial_good, partial_bad = rows
    assert full_good["chars"] == len(FULL_RECIPE)
    assert full_good["found_ingredients"] is True
    assert full_good["found_instructions"] is True
    assert full_good["error"] == ""

    assert full_bad["chars"] == 0
    assert full_bad["found_ingredients"] is False
    assert full_bad["found_instructions"] is False
    assert full_bad["error"] == "RuntimeError: cannot decode file"

    assert partial_good["chars"] == len(PARTIAL_RECIPE)
    assert partial_good["found_ingredients"] is True
    assert partial_good["found_instructions"] is False
    assert partial_good["error"] == ""

    assert partial_bad["chars"] == 0
    assert partial_bad["found_ingredients"] is False
    assert partial_bad["found_instructions"] is False
    assert partial_bad["error"] == "RuntimeError: cannot decode file"

    assert good.calls == [tmp_path / "full.txt", tmp_path / "partial.txt"]
    assert bad.calls == [tmp_path / "full.txt", tmp_path / "partial.txt"]
    assert _snapshot_tree(tmp_path) == before


def test_error_collapsed_to_one_line_and_capped_at_200_chars(
    bakeoff: ModuleType, tmp_path: Path
) -> None:
    (tmp_path / "a.txt").write_text(FULL_RECIPE, encoding="utf-8")
    long_msg = "line one\n\tline two\r\n" + ("x" * 300)

    reg = Registry()
    reg.register(RaisingConverter("loud", ValueError(long_msg)))

    rows = bakeoff.run_bakeoff(tmp_path, reg, sample=5)
    assert len(rows) == 1
    err = rows[0]["error"]
    assert "\n" not in err
    assert "\r" not in err
    assert "\t" not in err
    assert len(err) == 200
    assert err.startswith("ValueError: line one line two ")


def test_non_str_converter_return_records_type_error(
    bakeoff: ModuleType, tmp_path: Path
) -> None:
    (tmp_path / "a.txt").write_text(FULL_RECIPE, encoding="utf-8")

    reg = Registry()
    reg.register(ReturningValueConverter("bytes_conv", b"raw bytes"))
    reg.register(ReturningValueConverter("none_conv", None))

    rows = bakeoff.run_bakeoff(tmp_path, reg, sample=5)
    assert len(rows) == 2
    assert rows[0]["error"] == "TypeError: converter returned bytes"
    assert rows[0]["chars"] == 0
    assert rows[0]["found_ingredients"] is False
    assert rows[0]["found_instructions"] is False

    assert rows[1]["error"] == "TypeError: converter returned NoneType"
    assert rows[1]["chars"] == 0


def test_parse_raw_exception_keeps_chars(
    bakeoff: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "a.txt").write_text(FULL_RECIPE, encoding="utf-8")

    def boom(text: str, filename: str) -> object:
        raise ValueError("broken\nparser")

    monkeypatch.setattr(bakeoff, "parse_raw", boom)

    reg = Registry()
    reg.register(ReadTextConverter("good"))

    rows = bakeoff.run_bakeoff(tmp_path, reg, sample=5)
    assert len(rows) == 1
    assert rows[0]["chars"] == len(FULL_RECIPE)
    assert rows[0]["found_ingredients"] is False
    assert rows[0]["found_instructions"] is False
    assert rows[0]["error"] == "parse: ValueError: broken parser"


def test_sampling_per_extension_exact_algorithm_and_row_order(
    bakeoff: ModuleType, tmp_path: Path
) -> None:
    txt_names = [f"t{i:02d}.txt" for i in range(6)]
    md_names = [f"m{i:02d}.md" for i in range(5)]
    for name in txt_names:
        (tmp_path / name).write_text(FULL_RECIPE, encoding="utf-8")
    for name in md_names:
        (tmp_path / name).write_text(PARTIAL_RECIPE, encoding="utf-8")

    reg = Registry()
    reg.register(ReadTextConverter("second_registered", (".txt", ".md")))
    reg.register(ReadTextConverter("first_alpha_registered_second", (".txt",)))

    seed = 42
    sample = 3
    rows = bakeoff.run_bakeoff(tmp_path, reg, sample=sample, seed=seed)

    expected_md = sorted(random.Random(seed).sample(sorted(md_names), sample))
    expected_txt = sorted(random.Random(seed).sample(sorted(txt_names), sample))

    expected_pairs = [
        *((name, "second_registered") for name in expected_md),
        *(
            (name, conv)
            for name in expected_txt
            for conv in ("second_registered", "first_alpha_registered_second")
        ),
    ]
    assert [(r["file"], r["converter"]) for r in rows] == expected_pairs


def test_recursive_posix_paths_case_insensitive_ext_and_skipping(
    bakeoff: ModuleType, tmp_path: Path
) -> None:
    root = tmp_path / ".hidden_root"
    root.mkdir()
    (root / "sub" / "nested").mkdir(parents=True)
    (root / "sub" / "nested" / "alpha.TXT").write_text(FULL_RECIPE, encoding="utf-8")
    (root / "beta.txt").write_text(PARTIAL_RECIPE, encoding="utf-8")

    # Should be skipped: hidden file, file in hidden dir, extension-less file
    (root / ".secret.txt").write_text(FULL_RECIPE, encoding="utf-8")
    (root / ".hidden_dir").mkdir()
    (root / ".hidden_dir" / "inside.txt").write_text(FULL_RECIPE, encoding="utf-8")
    (root / "sub" / ".deep_hidden").mkdir()
    (root / "sub" / ".deep_hidden" / "inside2.txt").write_text(
        FULL_RECIPE, encoding="utf-8"
    )
    (root / "README").write_text(FULL_RECIPE, encoding="utf-8")

    reg = Registry()
    reg.register(ReadTextConverter("plain", (".txt",)))

    rows = bakeoff.run_bakeoff(root, reg, sample=10)
    assert [r["file"] for r in rows] == ["beta.txt", "sub/nested/alpha.TXT"]


def test_symlinks_are_skipped(bakeoff: ModuleType, tmp_path: Path) -> None:
    input_dir = tmp_path / "input"
    input_dir.mkdir()
    real_file = input_dir / "real.txt"
    real_file.write_text(FULL_RECIPE, encoding="utf-8")

    outside = tmp_path / "outside"
    outside.mkdir()
    outside_file = outside / "other.txt"
    outside_file.write_text(FULL_RECIPE, encoding="utf-8")

    try:
        (input_dir / "link.txt").symlink_to(real_file)
        (input_dir / "linked_dir").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("symlinks are not permitted in this environment")

    reg = Registry()
    reg.register(ReadTextConverter("plain", (".txt",)))

    rows = bakeoff.run_bakeoff(input_dir, reg, sample=10)
    assert [r["file"] for r in rows] == ["real.txt"]


def test_unavailable_converter_skipped_and_no_converter_row(
    bakeoff: ModuleType, tmp_path: Path
) -> None:
    (tmp_path / "a.txt").write_text(FULL_RECIPE, encoding="utf-8")
    (tmp_path / "b.xyz").write_text("mystery", encoding="utf-8")

    reg = Registry()
    available = ReadTextConverter("avail", (".txt",), is_available=True)
    unavailable = ReadTextConverter("unavail", (".txt",), is_available=False)
    broken = BrokenAvailabilityConverter()
    only_unavail_xyz = ReadTextConverter("xyz_off", (".xyz",), is_available=False)
    reg.register(unavailable)
    reg.register(broken)
    reg.register(available)
    reg.register(only_unavail_xyz)

    rows = bakeoff.run_bakeoff(tmp_path, reg, sample=10)
    assert unavailable.calls == []
    assert broken.called is False
    assert only_unavail_xyz.calls == []
    assert available.calls == [tmp_path / "a.txt"]

    assert len(rows) == 2
    assert rows[0]["file"] == "a.txt"
    assert rows[0]["converter"] == "avail"
    assert rows[0]["error"] == ""

    assert rows[1] == {
        "file": "b.xyz",
        "converter": None,
        "seconds": 0.0,
        "chars": 0,
        "found_ingredients": False,
        "found_instructions": False,
        "error": "no converter for '.xyz'",
    }


def test_seconds_reflects_convert_duration(
    bakeoff: ModuleType, tmp_path: Path
) -> None:
    (tmp_path / "slow.txt").write_text(FULL_RECIPE, encoding="utf-8")

    reg = Registry()
    reg.register(ReadTextConverter("slow", (".txt",), delay=0.03))

    rows = bakeoff.run_bakeoff(tmp_path, reg, sample=5)
    assert len(rows) == 1
    assert rows[0]["seconds"] >= 0.025


@pytest.mark.parametrize("bad_sample", [0, -1, -100, True, False])
def test_run_bakeoff_rejects_bad_sample(
    bakeoff: ModuleType, tmp_path: Path, bad_sample: object
) -> None:
    with pytest.raises(ValueError):
        bakeoff.run_bakeoff(tmp_path, Registry(), sample=bad_sample)


def test_run_bakeoff_rejects_missing_or_file_input_dir(
    bakeoff: ModuleType, tmp_path: Path
) -> None:
    missing = tmp_path / "does_not_exist"
    with pytest.raises(FileNotFoundError):
        bakeoff.run_bakeoff(missing, Registry(), sample=5)

    not_a_dir = tmp_path / "plain.txt"
    not_a_dir.write_text("hi", encoding="utf-8")
    with pytest.raises(FileNotFoundError):
        bakeoff.run_bakeoff(not_a_dir, Registry(), sample=5)


def test_render_bakeoff_exact_markdown(bakeoff: ModuleType) -> None:
    rows = [
        {
            "file": "a.txt",
            "converter": "fast",
            "seconds": 0.012,
            "chars": 120,
            "found_ingredients": True,
            "found_instructions": False,
            "error": "",
        },
        {
            "file": "b.TXT",
            "converter": "fast",
            "seconds": 0.028,
            "chars": 240,
            "found_ingredients": True,
            "found_instructions": True,
            "error": "",
        },
        {
            "file": "a.txt",
            "converter": "err_conv",
            "seconds": 0.005,
            "chars": 0,
            "found_ingredients": False,
            "found_instructions": False,
            "error": "ValueError: bad | value\nnext line",
        },
        {
            "file": "c.xyz",
            "converter": None,
            "seconds": 0.0,
            "chars": 0,
            "found_ingredients": False,
            "found_instructions": False,
            "error": "no converter for '.xyz'",
        },
    ]

    actual = bakeoff.render_bakeoff(rows, sample=5, seed=7)
    expected = (
        "# Converter bake-off\n"
        "\n"
        "Sample: up to 5 files per extension, seed 7\n"
        "\n"
        "## Summary\n"
        "\n"
        "| Extension | Converter | Files | Errors | Ingredients found | Instructions found | Mean seconds |\n"
        "|---|---|---:|---:|---:|---:|---:|\n"
        "| .txt | fast | 2 | 0 | 2 | 1 | 0.020 |\n"
        "| .txt | err_conv | 1 | 1 | 0 | 0 | 0.005 |\n"
        "| .xyz | (none) | 1 | 1 | 0 | 0 | 0.000 |\n"
        "\n"
        "## Results\n"
        "\n"
        "| File | Converter | Seconds | Chars | Ingredients | Instructions | Error |\n"
        "|---|---|---:|---:|---|---|---|\n"
        "| a.txt | fast | 0.012 | 120 | yes | no |  |\n"
        "| b.TXT | fast | 0.028 | 240 | yes | yes |  |\n"
        "| a.txt | err_conv | 0.005 | 0 | no | no | ValueError: bad \\| value next line |\n"
        "| c.xyz | (none) | 0.000 | 0 | no | no | no converter for '.xyz' |\n"
    )
    assert actual == expected


def test_main_writes_report_and_never_leaks_recipe_text(
    bakeoff: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    input_dir = tmp_path / "recipes"
    input_dir.mkdir()
    (input_dir / "one.txt").write_text(FULL_RECIPE, encoding="utf-8")
    (input_dir / "two.txt").write_text(PARTIAL_RECIPE, encoding="utf-8")

    out_file = tmp_path / "nested" / "out" / "report.md"
    out_file.parent.mkdir(parents=True)
    out_file.write_text("stale report content", encoding="utf-8")

    seen_plugins_dirs: list[Path | None] = []

    def fake_discover(extra_dir: Path | None) -> Registry:
        seen_plugins_dirs.append(extra_dir)
        reg = Registry()
        reg.register(ReadTextConverter("fake_a"))
        reg.register(RaisingConverter("fake_b", RuntimeError("nope")))
        return reg

    monkeypatch.setattr(bakeoff, "discover", fake_discover)

    code = bakeoff.main(
        [str(input_dir), "--sample", "5", "--seed", "3", "--out", str(out_file)]
    )
    assert code == 0
    assert seen_plugins_dirs == [None]

    captured = capsys.readouterr()
    assert captured.err == ""
    assert captured.out == f"Wrote {out_file} (4 rows, 2 files)\n"

    report_text = out_file.read_text(encoding="utf-8")
    assert "stale report content" not in report_text
    for sentinel in (
        "SECRET_RECIPE_SENTINEL_42",
        "SECRET_PARTIAL_SENTINEL_99",
        "Simple Oat Porridge",
        "rolled oats",
        "olive oil",
    ):
        assert sentinel not in captured.out
        assert sentinel not in captured.err
        assert sentinel not in report_text

    assert "## Summary" in report_text
    assert "## Results" in report_text
    assert "Sample: up to 5 files per extension, seed 3" in report_text


def test_main_default_out_under_chdir_and_plugins_dir(
    bakeoff: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    input_dir = tmp_path / "in"
    input_dir.mkdir()
    (input_dir / "a.txt").write_text(FULL_RECIPE, encoding="utf-8")
    plugins_dir = tmp_path / "extra_plugins"
    plugins_dir.mkdir()

    seen: list[Path | None] = []

    def fake_discover(extra_dir: Path | None) -> Registry:
        seen.append(extra_dir)
        reg = Registry()
        reg.register(ReadTextConverter("fake_txt"))
        return reg

    monkeypatch.setattr(bakeoff, "discover", fake_discover)
    monkeypatch.chdir(work_dir)

    code = bakeoff.main([str(input_dir), "--plugins-dir", str(plugins_dir)])
    assert code == 0
    assert seen == [plugins_dir]

    default_out = Path(".private") / "bakeoff.md"
    assert (work_dir / default_out).is_file()
    captured = capsys.readouterr()
    assert captured.out == f"Wrote {default_out} (1 rows, 1 files)\n"
    assert captured.err == ""


def test_main_usage_errors_return_2_and_write_nothing(
    bakeoff: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    valid_input = tmp_path / "valid"
    valid_input.mkdir()
    file_not_dir = tmp_path / "file.txt"
    file_not_dir.write_text("hello", encoding="utf-8")
    out_file = tmp_path / "should_not_exist.md"

    called = False

    def fail_if_called(extra_dir: Path | None) -> Registry:
        nonlocal called
        called = True
        return Registry()

    monkeypatch.setattr(bakeoff, "discover", fail_if_called)

    argparse_cases = [
        [],
        [str(valid_input), "--sample", "many", "--out", str(out_file)],
    ]
    validation_cases = [
        [str(tmp_path / "missing"), "--out", str(out_file)],
        [str(file_not_dir), "--out", str(out_file)],
        [str(valid_input), "--sample", "0", "--out", str(out_file)],
        [str(valid_input), "--sample", "-3", "--out", str(out_file)],
        [
            str(valid_input),
            "--plugins-dir",
            str(tmp_path / "no_such_plugins"),
            "--out",
            str(out_file),
        ],
    ]

    for argv in argparse_cases:
        code = bakeoff.main(argv)
        captured = capsys.readouterr()
        assert code == 2, f"expected 2 for {argv!r}, got {code}"
        assert captured.out == ""
        assert captured.err.strip() != ""
        assert not out_file.exists()

    for argv in validation_cases:
        code = bakeoff.main(argv)
        captured = capsys.readouterr()
        assert code == 2, f"expected 2 for {argv!r}, got {code}"
        assert captured.out == ""
        assert captured.err.startswith("error: ")
        assert len(captured.err.splitlines()) == 1
        assert not out_file.exists()

    assert called is False


def test_main_write_oserror_returns_1(
    bakeoff: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    input_dir = tmp_path / "in"
    input_dir.mkdir()
    (input_dir / "a.txt").write_text(FULL_RECIPE, encoding="utf-8")
    out_is_dir = tmp_path / "dir_as_out"
    out_is_dir.mkdir()

    monkeypatch.setattr(bakeoff, "discover", lambda _extra: Registry())

    code = bakeoff.main([str(input_dir), "--out", str(out_is_dir)])
    captured = capsys.readouterr()
    assert code == 1
    assert captured.out == ""
    assert captured.err.startswith("error: ")
    assert len(captured.err.splitlines()) == 1


def test_main_help_returns_0_and_lists_all_options(
    bakeoff: ModuleType, capsys: pytest.CaptureFixture[str]
) -> None:
    code = bakeoff.main(["--help"])
    captured = capsys.readouterr()
    assert code == 0
    assert captured.err == ""
    for option in ("--sample", "--seed", "--out", "--plugins-dir"):
        assert option in captured.out
