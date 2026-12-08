"""Tests for configuration loading and the Recipeinator CLI."""

from __future__ import annotations

import json
import runpy
import sys
import tomllib
from pathlib import Path

import httpx
import pytest

import recipeinator.cli as cli_mod
from recipeinator.cli import build_ai, main
from recipeinator.config import (
    AI_CHOICES,
    CONFIG_ENV,
    Config,
    ConfigError,
    default_config_path,
    load_config,
)
from recipeinator.plugins.ai import OpenAICompat, PromptFile

GOOD_RECIPE_TEXT = """\
Simple Toast

Ingredients:
- 2 slices bread
- 1 tbsp butter

Directions:
1. Toast the bread until golden.
2. Spread butter over the warm toast.
"""

HEADINGLESS_RECIPE_TEXT = """\
Quick Lemon Water
Stir 2 tbsp lemon juice into 1 cup cold water and serve chilled.
"""


@pytest.fixture(autouse=True)
def isolate_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Isolate every test from the real user's home directory and env vars."""
    fake_home = tmp_path / "home"
    fake_home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))
    monkeypatch.setenv("APPDATA", str(fake_home / "AppData" / "Roaming"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(fake_home / ".config"))
    for var in (
        CONFIG_ENV,
        "RECIPEINATOR_PLUGINS_DIR",
        "RECIPEINATOR_AI_SUPPLIER",
        "RECIPEINATOR_OPENAI_BASE_URL",
        "RECIPEINATOR_OPENAI_MODEL",
        "RECIPEINATOR_OPENAI_API_KEY_ENV",
    ):
        monkeypatch.delenv(var, raising=False)
    return fake_home


def _write_good_recipe(folder: Path, name: str = "toast.txt") -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    path.write_text(GOOD_RECIPE_TEXT, encoding="utf-8")
    return path


def test_config_positional_field_order() -> None:
    cfg = Config(None, "none", None, None, None)
    assert cfg.plugins_dir is None
    assert cfg.ai_supplier == "none"
    assert cfg.openai_base_url is None
    assert cfg.openai_model is None
    assert cfg.openai_api_key_env is None


def test_default_config_path_platforms(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_home = tmp_path / "fake_home"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: fake_home))

    # Windows with APPDATA
    win_appdata = tmp_path / "win_appdata"
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("APPDATA", str(win_appdata))
    assert default_config_path() == win_appdata / "recipeinator" / "config.toml"

    # Windows with empty / unset APPDATA
    monkeypatch.setenv("APPDATA", "")
    assert (
        default_config_path()
        == fake_home / "AppData" / "Roaming" / "recipeinator" / "config.toml"
    )
    monkeypatch.delenv("APPDATA", raising=False)
    assert (
        default_config_path()
        == fake_home / "AppData" / "Roaming" / "recipeinator" / "config.toml"
    )

    # macOS
    monkeypatch.setattr(sys, "platform", "darwin")
    assert (
        default_config_path()
        == fake_home
        / "Library"
        / "Application Support"
        / "recipeinator"
        / "config.toml"
    )

    # Linux with XDG_CONFIG_HOME
    xdg_dir = tmp_path / "xdg"
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg_dir))
    assert default_config_path() == xdg_dir / "recipeinator" / "config.toml"

    # Linux with empty / unset XDG_CONFIG_HOME
    monkeypatch.setenv("XDG_CONFIG_HOME", "")
    assert default_config_path() == fake_home / ".config" / "recipeinator" / "config.toml"
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    assert default_config_path() == fake_home / ".config" / "recipeinator" / "config.toml"


def test_import_good_recipe_success(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    in_dir = tmp_path / "in"
    out_dir = tmp_path / "out"
    _write_good_recipe(in_dir)

    code = main(["import", str(in_dir), str(out_dir)])
    captured = capsys.readouterr()

    assert code == 0
    assert captured.err == ""
    assert (out_dir / "recipes" / "simple-toast.md").is_file()
    assert (out_dir / "import-report.md").is_file()
    assert captured.out.splitlines() == [
        "Files: 1",
        "Converted: 1",
        "Awaiting AI: 0",
        "Skipped (menu plans): 0",
        "Duplicate groups: 0",
        "Failed: 0",
        f"Report: {out_dir / 'import-report.md'}",
    ]
    assert "Ingredients:" not in captured.out
    assert "Prompts:" not in captured.out


def test_import_relative_output_path_not_resolved(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.chdir(tmp_path)
    in_dir = tmp_path / "in"
    _write_good_recipe(in_dir)

    code = main(["import", "in", "rel_out"])
    captured = capsys.readouterr()

    assert code == 0
    expected_report = Path("rel_out") / "import-report.md"
    assert f"Report: {expected_report}" in captured.out.splitlines()


def test_failing_file_still_exits_zero(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    in_dir = tmp_path / "in"
    out_dir = tmp_path / "out"
    in_dir.mkdir()
    (in_dir / "empty.txt").write_text("", encoding="utf-8")

    code = main(["import", str(in_dir), str(out_dir)])
    captured = capsys.readouterr()

    assert code == 0
    assert captured.err == ""
    assert "Files: 1" in captured.out.splitlines()
    assert "Converted: 0" in captured.out.splitlines()
    assert "Failed: 1" in captured.out.splitlines()


def test_missing_input_exits_two_and_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    missing_in = tmp_path / "no_such_dir"
    out_dir = tmp_path / "out"

    code = main(["import", str(missing_in), str(out_dir)])
    captured = capsys.readouterr()

    assert code == 2
    assert captured.out == ""
    assert f"error: input folder not found: {missing_in}" in captured.err
    assert not out_dir.exists()


def test_output_file_not_folder_exits_two(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    in_dir = tmp_path / "in"
    _write_good_recipe(in_dir)
    out_file = tmp_path / "already_a_file"
    out_file.write_text("keep me", encoding="utf-8")

    code = main(["import", str(in_dir), str(out_file)])
    captured = capsys.readouterr()

    assert code == 2
    assert captured.out == ""
    assert captured.err.startswith("error: ")
    assert out_file.read_text(encoding="utf-8") == "keep me"


def test_earlier_import_in_output_exits_two_and_stays_untouched(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    in_dir = tmp_path / "in"
    out_dir = tmp_path / "out"
    _write_good_recipe(in_dir)

    assert main(["import", str(in_dir), str(out_dir)]) == 0
    capsys.readouterr()

    report_path = out_dir / "import-report.md"
    recipe_path = out_dir / "recipes" / "simple-toast.md"
    orig_report = report_path.read_text(encoding="utf-8")
    orig_recipe = recipe_path.read_text(encoding="utf-8")

    code = main(["import", str(in_dir), str(out_dir)])
    captured = capsys.readouterr()

    assert code == 2
    assert captured.out == ""
    assert captured.err.startswith("error: ")
    assert "choose an empty folder" in captured.err
    assert report_path.read_text(encoding="utf-8") == orig_report
    assert recipe_path.read_text(encoding="utf-8") == orig_recipe


def test_existing_output_with_unrelated_files_succeeds(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    in_dir = tmp_path / "in"
    out_dir = tmp_path / "out"
    _write_good_recipe(in_dir)
    out_dir.mkdir()
    unrelated = out_dir / "notes.txt"
    unrelated.write_text("unrelated file", encoding="utf-8")

    code = main(["import", str(in_dir), str(out_dir)])
    captured = capsys.readouterr()

    assert code == 0
    assert captured.err == ""
    assert unrelated.read_text(encoding="utf-8") == "unrelated file"
    assert (out_dir / "import-report.md").is_file()


def test_help_and_import_help_return_zero(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["--help"]) == 0
    top_out = capsys.readouterr().out
    assert "recipeinator" in top_out
    assert "import" in top_out

    assert main(["import", "--help"]) == 0
    help_out = capsys.readouterr().out
    for expected in (
        "--config",
        "--ai",
        "--plugins-dir",
        "--openai-base-url",
        "--openai-model",
        "none",
        "prompt_file",
        "openai_compat",
        "RECIPEINATOR_CONFIG",
        "openai_api_key_env",
    ):
        assert expected in help_out
    assert "--api-key" not in help_out


@pytest.mark.parametrize(
    "argv",
    [
        [],
        ["unknown"],
        ["import"],
        ["import", "only_one_arg"],
        ["import", "in_dir", "out_dir", "--ai", "bogus"],
    ],
)
def test_usage_errors_return_two(
    argv: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(argv)
    captured = capsys.readouterr()
    assert code == 2
    assert captured.out == ""
    assert captured.err != ""


def test_prompt_file_writes_prompt_and_prints_prompts_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    in_dir = tmp_path / "in"
    out_dir = tmp_path / "out"
    in_dir.mkdir()
    (in_dir / "lemon.txt").write_text(HEADINGLESS_RECIPE_TEXT, encoding="utf-8")

    code = main(["import", str(in_dir), str(out_dir), "--ai", "prompt_file"])
    captured = capsys.readouterr()

    assert code == 0
    assert captured.err == ""
    assert (out_dir / "prompts" / "0001.md").is_file()
    assert captured.out.splitlines() == [
        "Files: 1",
        "Converted: 0",
        "Awaiting AI: 1",
        "Skipped (menu plans): 0",
        "Duplicate groups: 0",
        "Failed: 0",
        f"Report: {out_dir / 'import-report.md'}",
        f"Prompts: {out_dir / 'prompts'}",
    ]


def test_openai_compat_sends_bearer_and_never_leaks_key_on_success_or_401(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    secret_key = "sk-test-secret-token-998877"
    monkeypatch.setenv("MY_KEY", secret_key)

    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text(
        'ai_supplier = "openai_compat"\n'
        'openai_base_url = "https://example.invalid/v1"\n'
        'openai_model = "test-model"\n'
        'openai_api_key_env = "MY_KEY"\n',
        encoding="utf-8",
    )

    in_dir = tmp_path / "in"
    in_dir.mkdir()
    (in_dir / "lemon.txt").write_text(HEADINGLESS_RECIPE_TEXT, encoding="utf-8")

    # 1. Successful call checks Authorization header and converts recipe
    seen_headers: list[dict[str, str]] = []
    ai_json = json.dumps(
        {
            "title": "Quick Lemon Water",
            "servings": None,
            "prep_time": None,
            "cook_time": None,
            "ingredients": [
                {
                    "amount": "2",
                    "unit": "tbsp",
                    "name": "lemon juice",
                    "preparation": None,
                    "group": None,
                },
                {
                    "amount": "1",
                    "unit": "cup",
                    "name": "cold water",
                    "preparation": None,
                    "group": None,
                },
            ],
            "instructions": ["Stir lemon juice into cold water and serve chilled."],
            "notes": None,
        }
    )

    def ok_handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append(dict(request.headers))
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": ai_json}}]},
        )

    def make_ok_ai(
        *, base_url: str, model: str, api_key: str | None = None
    ) -> OpenAICompat:
        return OpenAICompat(
            base_url,
            model,
            api_key=api_key,
            transport=httpx.MockTransport(ok_handler),
        )

    monkeypatch.setattr(cli_mod, "OpenAICompat", make_ok_ai)

    out_ok = tmp_path / "out_ok"
    code = main(["import", str(in_dir), str(out_ok), "--config", str(cfg_path)])
    captured = capsys.readouterr()

    assert code == 0
    assert len(seen_headers) == 1
    assert seen_headers[0]["authorization"] == f"Bearer {secret_key}"
    assert "Converted: 1" in captured.out.splitlines()
    report_ok = (out_ok / "import-report.md").read_text(encoding="utf-8")
    assert secret_key not in captured.out
    assert secret_key not in captured.err
    assert secret_key not in report_ok

    # 2. HTTP 401 echoing the key must redact it everywhere
    def err_401_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            401,
            text=f"Unauthorized: rejected token {secret_key}",
        )

    def make_err_ai(
        *, base_url: str, model: str, api_key: str | None = None
    ) -> OpenAICompat:
        return OpenAICompat(
            base_url,
            model,
            api_key=api_key,
            transport=httpx.MockTransport(err_401_handler),
        )

    monkeypatch.setattr(cli_mod, "OpenAICompat", make_err_ai)

    out_401 = tmp_path / "out_401"
    code = main(["import", str(in_dir), str(out_401), "--config", str(cfg_path)])
    captured = capsys.readouterr()

    assert code == 0
    assert "Failed: 1" in captured.out.splitlines()
    report_401 = (out_401 / "import-report.md").read_text(encoding="utf-8")
    assert secret_key not in captured.out
    assert secret_key not in captured.err
    assert secret_key not in report_401
    assert "401" in report_401


def test_openai_compat_unset_key_env_warns_and_sends_no_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("MISSING_KEY_VAR", raising=False)
    received: dict[str, object] = {}

    def fake_factory(
        *, base_url: str, model: str, api_key: str | None = None
    ) -> OpenAICompat:
        received["api_key"] = api_key
        return OpenAICompat(base_url, model, api_key=api_key)

    monkeypatch.setattr(cli_mod, "OpenAICompat", fake_factory)

    cfg = Config(
        ai_supplier="openai_compat",
        openai_base_url="http://localhost:11434/v1",
        openai_model="local-model",
        openai_api_key_env="MISSING_KEY_VAR",
    )
    build_ai(cfg, tmp_path)
    captured = capsys.readouterr()

    assert received["api_key"] is None
    assert (
        "warning: environment variable MISSING_KEY_VAR is not set; sending no API key"
        in captured.err
    )


def test_forbidden_api_key_keys_in_toml_warn_without_value(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    secret_a = "super-secret-value-alpha"
    secret_b = "super-secret-value-beta"
    cfg_path = tmp_path / "config.toml"
    cfg_path.write_text(
        f'openai_api_key = "{secret_a}"\n'
        f'api_key = "{secret_b}"\n'
        'colour = "blue"\n'
        'ai_supplier = "none"\n',
        encoding="utf-8",
    )

    cfg = load_config(cfg_path)
    captured = capsys.readouterr()

    assert cfg == Config()
    assert "openai_api_key" in captured.err
    assert "api_key" in captured.err
    assert "openai_api_key_env" in captured.err
    assert "colour" in captured.err
    assert secret_a not in captured.err
    assert secret_b not in captured.err
    assert captured.out == ""


def test_missing_openai_base_url_and_model_exits_two(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    in_dir = tmp_path / "in"
    out_dir = tmp_path / "out"
    _write_good_recipe(in_dir)

    # Both missing
    code = main(["import", str(in_dir), str(out_dir), "--ai", "openai_compat"])
    captured = capsys.readouterr()
    assert code == 2
    assert captured.out == ""
    assert "openai_base_url" in captured.err
    assert "openai_model" in captured.err
    assert not out_dir.exists()

    # Only model missing
    code = main(
        [
            "import",
            str(in_dir),
            str(out_dir),
            "--ai",
            "openai_compat",
            "--openai-base-url",
            "http://localhost:11434/v1",
        ]
    )
    captured = capsys.readouterr()
    assert code == 2
    assert "openai_model" in captured.err
    assert "openai_base_url" not in captured.err
    assert not out_dir.exists()


def test_config_location_and_value_precedence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # 1. Config file location precedence: --config > RECIPEINATOR_CONFIG > default_config_path()
    default_cfg = default_config_path()
    default_cfg.parent.mkdir(parents=True, exist_ok=True)
    default_cfg.write_text(
        'ai_supplier = "prompt_file"\n'
        'openai_base_url = "https://from-default.invalid/v1"\n'
        'openai_model = "model-default"\n',
        encoding="utf-8",
    )
    assert load_config(None).openai_model == "model-default"

    env_cfg = tmp_path / "env_config.toml"
    env_cfg.write_text(
        'ai_supplier = "openai_compat"\n'
        'openai_base_url = "https://from-env-file.invalid/v1"\n'
        'openai_model = "model-env-file"\n',
        encoding="utf-8",
    )
    monkeypatch.setenv(CONFIG_ENV, str(env_cfg))
    assert load_config(None).openai_model == "model-env-file"

    cli_cfg = tmp_path / "cli_config.toml"
    cli_cfg.write_text(
        'ai_supplier = "openai_compat"\n'
        'openai_base_url = "https://from-cli-file.invalid/v1"\n'
        'openai_model = "model-cli-file"\n',
        encoding="utf-8",
    )
    assert load_config(cli_cfg).openai_model == "model-cli-file"

    # 2. Value precedence: CLI flag > env var > config file > default
    monkeypatch.setenv("RECIPEINATOR_OPENAI_MODEL", "model-from-env")
    monkeypatch.setenv("RECIPEINATOR_OPENAI_BASE_URL", "https://from-env.invalid/v1")
    loaded = load_config(cli_cfg)
    assert loaded.openai_model == "model-from-env"
    assert loaded.openai_base_url == "https://from-env.invalid/v1"

    captured_ai_args: dict[str, object] = {}

    def spy_openai(
        *, base_url: str, model: str, api_key: str | None = None
    ) -> OpenAICompat:
        captured_ai_args["base_url"] = base_url
        captured_ai_args["model"] = model
        captured_ai_args["api_key"] = api_key
        return OpenAICompat(base_url, model, api_key=api_key)

    monkeypatch.setattr(cli_mod, "OpenAICompat", spy_openai)

    in_dir = tmp_path / "in"
    out_dir = tmp_path / "out"
    _write_good_recipe(in_dir)

    code = main(
        [
            "import",
            str(in_dir),
            str(out_dir),
            "--config",
            str(cli_cfg),
            "--openai-model",
            "model-from-flag",
        ]
    )
    capsys.readouterr()

    assert code == 0
    assert captured_ai_args == {
        "base_url": "https://from-env.invalid/v1",
        "model": "model-from-flag",
        "api_key": None,
    }


def test_relative_plugins_dir_in_toml_loads_custom_converter(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg_dir = tmp_path / "cfg_holder"
    plugins_dir = cfg_dir / "my_plugins"
    plugins_dir.mkdir(parents=True)

    plugin_file = plugins_dir / "rec_converter.py"
    plugin_file.write_text(
        "from pathlib import Path\n"
        "\n"
        "class RecConverter:\n"
        "    name = 'rec_custom'\n"
        "    extensions = ('.rec',)\n"
        "    def available(self) -> bool:\n"
        "        return True\n"
        "    def convert(self, path: Path) -> str:\n"
        "        return path.read_text(encoding='utf-8')\n"
        "\n"
        "PLUGINS = [RecConverter()]\n",
        encoding="utf-8",
    )

    cfg_path = cfg_dir / "config.toml"
    cfg_path.write_text('plugins_dir = "my_plugins"\n', encoding="utf-8")

    in_dir = tmp_path / "in"
    out_dir = tmp_path / "out"
    in_dir.mkdir()
    (in_dir / "oatmeal.rec").write_text(GOOD_RECIPE_TEXT, encoding="utf-8")

    code = main(["import", str(in_dir), str(out_dir), "--config", str(cfg_path)])
    captured = capsys.readouterr()

    assert code == 0
    assert captured.err == ""
    assert "Converted: 1" in captured.out.splitlines()
    assert (out_dir / "recipes" / "simple-toast.md").is_file()


def test_missing_plugins_dir_exits_two(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    in_dir = tmp_path / "in"
    out_dir = tmp_path / "out"
    _write_good_recipe(in_dir)
    missing_plugins = tmp_path / "does_not_exist_plugins"

    code = main(
        [
            "import",
            str(in_dir),
            str(out_dir),
            "--plugins-dir",
            str(missing_plugins),
        ]
    )
    captured = capsys.readouterr()

    assert code == 2
    assert captured.out == ""
    assert str(missing_plugins) in captured.err
    assert not out_dir.exists()


def test_config_errors_invalid_files_and_types(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="config file not found"):
        load_config(tmp_path / "missing.toml")

    bad_utf8 = tmp_path / "bad_utf8.toml"
    bad_utf8.write_bytes(b"\xff\xfe\x00")
    with pytest.raises(ConfigError, match="bad_utf8.toml"):
        load_config(bad_utf8)

    bad_toml = tmp_path / "bad_toml.toml"
    bad_toml.write_text("ai_supplier = [unterminated", encoding="utf-8")
    with pytest.raises(ConfigError, match="bad_toml.toml"):
        load_config(bad_toml)

    bad_type = tmp_path / "bad_type.toml"
    bad_type.write_text("openai_model = 123\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="openai_model"):
        load_config(bad_type)

    bad_ai = tmp_path / "bad_ai.toml"
    bad_ai.write_text('ai_supplier = "magic"\n', encoding="utf-8")
    with pytest.raises(ConfigError, match="magic"):
        load_config(bad_ai)


def test_unexpected_runtime_error_exits_one_without_traceback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    in_dir = tmp_path / "in"
    out_dir = tmp_path / "out"
    _write_good_recipe(in_dir)

    def boom(*args: object, **kwargs: object) -> object:
        raise RuntimeError("disk exploded")

    monkeypatch.setattr(cli_mod, "run_import", boom)

    code = main(["import", str(in_dir), str(out_dir)])
    captured = capsys.readouterr()

    assert code == 1
    assert captured.out == ""
    assert captured.err.strip() == "error: import stopped: RuntimeError: disk exploded"
    assert "Traceback" not in captured.err


def test_build_ai_returns_expected_types(tmp_path: Path) -> None:
    assert AI_CHOICES == ("none", "prompt_file", "openai_compat")
    assert build_ai(Config(ai_supplier="none"), tmp_path) is None
    assert isinstance(build_ai(Config(ai_supplier="prompt_file"), tmp_path), PromptFile)


def test_pyproject_scripts_entry() -> None:
    pyproject_path = Path(__file__).resolve().parent.parent / "pyproject.toml"
    data = tomllib.loads(pyproject_path.read_text(encoding="utf-8"))
    assert data["project"]["scripts"] == {"recipeinator": "recipeinator.cli:main"}


def test_python_m_recipeinator_help(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["recipeinator", "--help"])
    with pytest.raises(SystemExit) as exc_info:
        runpy.run_module("recipeinator", run_name="__main__")
    assert exc_info.value.code == 0
    captured = capsys.readouterr()
    assert "recipeinator" in captured.out
    assert "import" in captured.out
