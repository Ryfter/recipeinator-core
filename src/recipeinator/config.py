"""Configuration loading and path resolution for Recipeinator."""

from __future__ import annotations

import os
import re
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from recipeinator.elevation import normalize_zip

AI_CHOICES = ("none", "prompt_file", "openai_compat")
CONFIG_ENV = "RECIPEINATOR_CONFIG"
DEFAULT_SHEET_TAB = "Recipes"

_SHEET_ID_RE = re.compile(r"[A-Za-z0-9_-]{20,}", re.ASCII)

_KNOWN_KEYS = frozenset(
    {
        "browser_path",
        "plugins_dir",
        "ai_supplier",
        "openai_base_url",
        "openai_model",
        "openai_api_key_env",
        "sheet_key_file",
        "sheet_id",
        "sheet_tab",
        "home_zip",
        "ai_provider",
    }
)
_FORBIDDEN_KEY_NAMES = frozenset({"api_key", "openai_api_key", "private_key"})


class ConfigError(ValueError):
    """Raised when configuration cannot be loaded or is invalid."""


def parse_sheet_id(value: str) -> str:
    """Extract and validate a Google Sheet ID from a bare ID or docs.google.com link."""
    if not isinstance(value, str):
        raise ValueError("invalid Google Sheet link or id")
    stripped = value.strip()
    if not stripped or any(ch.isspace() for ch in stripped):
        raise ValueError("invalid Google Sheet link or id")
    if _SHEET_ID_RE.fullmatch(stripped) is not None:
        return stripped
    if not stripped.startswith("https://docs.google.com/"):
        raise ValueError("invalid Google Sheet link or id")
    parsed = urlsplit(stripped)
    if parsed.scheme != "https" or parsed.netloc != "docs.google.com":
        raise ValueError("invalid Google Sheet link or id")
    prefix = "/spreadsheets/d/"
    if not parsed.path.startswith(prefix):
        raise ValueError("invalid Google Sheet link or id")
    rest = parsed.path[len(prefix) :]
    candidate = rest.split("/", 1)[0]
    if _SHEET_ID_RE.fullmatch(candidate) is None:
        raise ValueError("invalid Google Sheet link or id")
    return candidate


@dataclass
class Config:
    plugins_dir: Path | None = None
    ai_supplier: str = "none"
    openai_base_url: str | None = None
    openai_model: str | None = None
    openai_api_key_env: str | None = None
    sheet_key_file: Path | None = field(default=None, repr=False)
    sheet_id: str | None = field(default=None, repr=False)
    sheet_tab: str = DEFAULT_SHEET_TAB
    home_zip: str | None = field(default=None, repr=False)
    browser_path: str | None = None


def default_config_path() -> Path:
    """Return the per-user default config.toml path for the current platform."""
    platform = sys.platform
    if platform.startswith("win"):
        appdata = os.environ.get("APPDATA")
        base = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
    elif platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        xdg = os.environ.get("XDG_CONFIG_HOME")
        base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "recipeinator" / "config.toml"


def _resolve_config_file(path: Path | None) -> Path | None:
    if path is not None:
        config_path = Path(path)
        if not config_path.is_file():
            raise ConfigError(f"config file not found: {config_path}")
        return config_path

    env_path = os.environ.get(CONFIG_ENV)
    if env_path:
        config_path = Path(env_path)
        if not config_path.is_file():
            raise ConfigError(f"config file not found: {config_path}")
        return config_path

    default_path = default_config_path()
    if default_path.is_file():
        return default_path
    return None


def load_config(path: Path | None = None) -> Config:
    """Load configuration from TOML file (if present) and environment overrides."""
    config_path = _resolve_config_file(path)

    plugins_dir: Path | None = None
    ai_supplier: str = "none"
    openai_base_url: str | None = None
    openai_model: str | None = None
    openai_api_key_env: str | None = None
    sheet_key_file: Path | None = None
    sheet_id_raw: str | None = None
    sheet_tab: str = DEFAULT_SHEET_TAB
    home_zip_raw: str | None = None
    browser_path_raw: str | None = None

    if config_path is not None:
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
            raise ConfigError(
                f"invalid TOML in config file {config_path}: {exc}"
            ) from exc

        for key, value in data.items():
            if key in _FORBIDDEN_KEY_NAMES:
                if key == "private_key":
                    print(
                        f"warning: config key '{key}' is ignored; service-account keys "
                        "must stay in their own JSON file referenced by 'sheet_key_file'",
                        file=sys.stderr,
                    )
                else:
                    print(
                        f"warning: config key '{key}' is ignored; API keys must come "
                        "from the environment variable named by 'openai_api_key_env'",
                        file=sys.stderr,
                    )
                continue
            if key not in _KNOWN_KEYS:
                print(
                    f"warning: unknown config key '{key}' ignored",
                    file=sys.stderr,
                )
                continue
            if key == "ai_provider":
                continue
            if not isinstance(value, str):
                raise ConfigError(f"config key '{key}' must be a string")
            if value == "":
                continue
            if key == "plugins_dir":
                p = Path(value)
                if not p.is_absolute():
                    p = config_path.parent / p
                plugins_dir = p
            elif key == "ai_supplier":
                ai_supplier = value
            elif key == "openai_base_url":
                openai_base_url = value
            elif key == "openai_model":
                openai_model = value
            elif key == "openai_api_key_env":
                openai_api_key_env = value
            elif key == "sheet_key_file":
                if value.strip():
                    p = Path(value.strip())
                    if not p.is_absolute():
                        p = config_path.parent / p
                    sheet_key_file = p
            elif key == "sheet_id":
                sheet_id_raw = value
            elif key == "sheet_tab":
                if value.strip():
                    sheet_tab = value.strip()
            elif key == "browser_path":
                browser_path_raw = value
            elif key == "home_zip":
                home_zip_raw = value

    env_plugins_dir = os.environ.get("RECIPEINATOR_PLUGINS_DIR")
    if env_plugins_dir:
        plugins_dir = Path(env_plugins_dir)

    env_ai_supplier = os.environ.get("RECIPEINATOR_AI_SUPPLIER")
    if env_ai_supplier:
        ai_supplier = env_ai_supplier

    env_base_url = os.environ.get("RECIPEINATOR_OPENAI_BASE_URL")
    if env_base_url:
        openai_base_url = env_base_url

    env_model = os.environ.get("RECIPEINATOR_OPENAI_MODEL")
    if env_model:
        openai_model = env_model

    env_api_key_env = os.environ.get("RECIPEINATOR_OPENAI_API_KEY_ENV")
    if env_api_key_env:
        openai_api_key_env = env_api_key_env

    env_sheet_key_file = os.environ.get("RECIPEINATOR_SHEET_KEY_FILE")
    if env_sheet_key_file and env_sheet_key_file.strip():
        sheet_key_file = Path(env_sheet_key_file.strip())

    env_sheet_id = os.environ.get("RECIPEINATOR_SHEET_ID")
    if env_sheet_id:
        sheet_id_raw = env_sheet_id

    env_sheet_tab = os.environ.get("RECIPEINATOR_SHEET_TAB")
    if env_sheet_tab and env_sheet_tab.strip():
        sheet_tab = env_sheet_tab.strip()

    env_home_zip = os.environ.get("RECIPEINATOR_HOME_ZIP")
    home_zip: str | None = None
    if home_zip_raw is not None:
        try:
            home_zip = normalize_zip(home_zip_raw)
        except ValueError:
            raise ConfigError(
                "config key 'home_zip' must be a 5-digit US zip code in quotes"
            ) from None
    if env_home_zip:
        try:
            home_zip = normalize_zip(env_home_zip)
        except ValueError:
            raise ConfigError(
                "environment variable 'RECIPEINATOR_HOME_ZIP' must be a "
                "5-digit US zip code"
            ) from None

    if ai_supplier not in AI_CHOICES:
        choices = ", ".join(AI_CHOICES)
        raise ConfigError(
            f"invalid ai_supplier {ai_supplier!r}; expected one of: {choices}"
        )

    sheet_id: str | None = None
    if sheet_id_raw is not None:
        try:
            sheet_id = parse_sheet_id(sheet_id_raw)
        except ValueError:
            raise ConfigError(
                "invalid sheet_id: expected a Google Sheet link or id"
            ) from None

    return Config(
        plugins_dir=plugins_dir,
        ai_supplier=ai_supplier,
        openai_base_url=openai_base_url,
        openai_model=openai_model,
        openai_api_key_env=openai_api_key_env,
        sheet_key_file=sheet_key_file,
        sheet_id=sheet_id,
        sheet_tab=sheet_tab,
        home_zip=home_zip,
        browser_path=browser_path_raw,
    )
