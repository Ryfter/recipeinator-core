"""Command-line interface for Recipeinator."""

from __future__ import annotations

import argparse
import dataclasses
import getpass
import ipaddress
import os
import socket
import sys
from collections.abc import Sequence
from pathlib import Path

from recipeinator import auth as auth_mod
from recipeinator import autostart as autostart_mod
from recipeinator import sheet as sheet_mod
from recipeinator.backup import BackupError, create_backup
from recipeinator.config import AI_CHOICES, CONFIG_ENV, Config, ConfigError, load_config
from recipeinator.ai_providers import host_kind, load_providers, provider_host
from recipeinator.loader import LoadReport, load_folder
from recipeinator.pipeline import run_import
from recipeinator.plugins.ai import OpenAICompat, PromptFile
from recipeinator.plugins.base import AiSupplier
from recipeinator.plugins.registry import discover
from recipeinator.report import REPORT_FILENAME, Report
from recipeinator.store import StoreError, default_db_path, open_store


def _print_error(message: str) -> None:
    one_line = message.replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
    print(f"error: {one_line}", file=sys.stderr)


def build_ai(config: Config, output_dir: Path) -> AiSupplier | None:
    """Build the configured AI fallback supplier, or None when disabled."""
    if config.ai_supplier == "none":
        return None
    if config.ai_supplier == "prompt_file":
        return PromptFile(output_dir)
    if config.ai_supplier == "openai_compat":
        missing: list[str] = []
        if not config.openai_base_url or not config.openai_base_url.strip():
            missing.append("openai_base_url")
        if not config.openai_model or not config.openai_model.strip():
            missing.append("openai_model")
        if missing:
            raise ConfigError(
                f"openai_compat requires: {', '.join(missing)}"
            )

        api_key: str | None = None
        if config.openai_api_key_env:
            env_value = os.environ.get(config.openai_api_key_env)
            if env_value:
                api_key = env_value
            else:
                print(
                    f"warning: environment variable {config.openai_api_key_env} "
                    "is not set; sending no API key",
                    file=sys.stderr,
                )

        return OpenAICompat(
            base_url=config.openai_base_url,
            model=config.openai_model,
            api_key=api_key,
        )

    choices = ", ".join(AI_CHOICES)
    raise ConfigError(
        f"invalid ai_supplier {config.ai_supplier!r}; expected one of: {choices}"
    )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="recipeinator",
        description="Convert a folder of recipes into normalized Markdown files.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    import_parser = subparsers.add_parser(
        "import",
        help="Import recipes from an input folder into an output folder.",
        description="Import recipes from INPUT into OUTPUT and write an import report.",
        epilog=(
            f"Configuration is read from --config, {CONFIG_ENV}, or the per-user "
            "config.toml when present. API keys are never stored in the config file; "
            "they come from the environment variable named by openai_api_key_env."
        ),
    )
    import_parser.add_argument(
        "input",
        metavar="INPUT",
        help="Folder containing source recipe files.",
    )
    import_parser.add_argument(
        "output",
        metavar="OUTPUT",
        help="Destination folder for converted recipes and import-report.md.",
    )
    import_parser.add_argument(
        "--config",
        metavar="FILE",
        default=None,
        help="Path to a TOML configuration file.",
    )
    import_parser.add_argument(
        "--ai",
        choices=AI_CHOICES,
        default=None,
        help="AI fallback supplier to use when deterministic parsing is incomplete.",
    )
    import_parser.add_argument(
        "--plugins-dir",
        metavar="DIR",
        default=None,
        help="Folder containing extra converter plugin .py files.",
    )
    import_parser.add_argument(
        "--openai-base-url",
        metavar="URL",
        default=None,
        help="Base URL for an OpenAI-compatible chat-completions endpoint.",
    )
    import_parser.add_argument(
        "--openai-model",
        metavar="MODEL",
        default=None,
        help="Model name for an OpenAI-compatible chat-completions endpoint.",
    )

    load_parser = subparsers.add_parser(
        "load",
        help="Load canonical recipe Markdown files from a folder into the database.",
        description="Recursively load recipe Markdown files from DIR into the SQLite store.",
    )
    load_parser.add_argument(
        "dir",
        metavar="DIR",
        help="Folder containing canonical recipe Markdown files.",
    )
    load_parser.add_argument(
        "--db",
        metavar="PATH",
        default=None,
        help="Path to the SQLite database file (defaults to RECIPEINATOR_DB or per-user recipes.db).",
    )
    load_parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Overwrite recipes edited in the app or loaded from another path.",
    )

    serve_parser = subparsers.add_parser(
        "serve",
        help="Start the local Recipeinator web server.",
        description="Run the Recipeinator web app against the SQLite database.",
    )
    serve_parser.add_argument(
        "--db",
        metavar="PATH",
        default=None,
        help="Path to the SQLite database file (defaults to RECIPEINATOR_DB or per-user recipes.db).",
    )
    serve_parser.add_argument(
        "--config",
        metavar="FILE",
        default=None,
        help="Path to a TOML configuration file.",
    )
    serve_parser.add_argument(
        "--media-dir",
        metavar="PATH",
        default=None,
        help="Folder for recipe pictures (defaults to RECIPEINATOR_MEDIA or <db>-media).",
    )
    serve_parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Address to bind the web server to (default: 127.0.0.1).",
    )
    serve_parser.add_argument(
        "--port",
        type=int,
        default=8000,
        help="Port to listen on (default: 8000).",
    )
    serve_parser.add_argument(
        "--allow-host",
        metavar="NAME",
        action="extend",
        nargs="+",
        default=[],
        help="Additional Host header name(s) to accept.",
    )

    backup_parser = subparsers.add_parser(
        "backup",
        help="Back up the database and recipe pictures to a ZIP file.",
        description="Write a timestamped backup ZIP containing recipes.db and media files.",
    )
    backup_parser.add_argument(
        "dest",
        metavar="DEST_DIR",
        help="Folder to write the backup ZIP into.",
    )
    backup_parser.add_argument(
        "--db",
        metavar="PATH",
        default=None,
        help="Path to the SQLite database file (defaults to RECIPEINATOR_DB or per-user recipes.db).",
    )
    backup_parser.add_argument(
        "--media-dir",
        metavar="DIR",
        default=None,
        help="Folder for recipe pictures (defaults to RECIPEINATOR_MEDIA or <db>-media).",
    )

    examples_parser = subparsers.add_parser(
        "export-examples",
        help="Write the corrected import examples to a JSON Lines file.",
        description=(
            "Write one JSON object per line (input, output, guess, cookbook) for every import "
            "you reviewed and saved. Refuses to overwrite an existing file."
        ),
    )
    examples_parser.add_argument("file", metavar="FILE.jsonl", help="New file to write.")
    examples_parser.add_argument(
        "--db",
        metavar="PATH",
        default=None,
        help="Path to the SQLite database file (defaults to RECIPEINATOR_DB or per-user recipes.db).",
    )

    password_parser = subparsers.add_parser(
        "password",
        help="Set, clear, or show the optional web password.",
        description="Manage the optional web login password. Passwords can only be changed here, never from the web.",
    )
    password_sub = password_parser.add_subparsers(
        dest="password_command", required=True
    )

    password_set_parser = password_sub.add_parser(
        "set",
        help="Set the web password.",
    )
    password_set_parser.add_argument(
        "--db",
        metavar="PATH",
        default=None,
        help="Path to the SQLite database file (defaults to RECIPEINATOR_DB or per-user recipes.db).",
    )
    password_set_parser.add_argument(
        "--stdin",
        action="store_true",
        help="Read the password from one line of standard input.",
    )

    password_clear_parser = password_sub.add_parser(
        "clear",
        help="Clear the web password.",
    )
    password_clear_parser.add_argument(
        "--db",
        metavar="PATH",
        default=None,
        help="Path to the SQLite database file (defaults to RECIPEINATOR_DB or per-user recipes.db).",
    )

    password_status_parser = password_sub.add_parser(
        "status",
        help="Show whether a web password is set.",
    )
    password_status_parser.add_argument(
        "--db",
        metavar="PATH",
        default=None,
        help="Path to the SQLite database file (defaults to RECIPEINATOR_DB or per-user recipes.db).",
    )

    token_parser = subparsers.add_parser(
        "token",
        help="Manage API access tokens.",
        description="Create, list, or revoke API tokens. A token secret is shown only once, when it is created.",
    )
    token_sub = token_parser.add_subparsers(dest="token_command", required=True)

    token_create_parser = token_sub.add_parser(
        "create",
        help="Create an API token and print its secret once.",
    )
    token_create_parser.add_argument(
        "name",
        metavar="NAME",
        help="Name for the API token.",
    )
    token_create_parser.add_argument(
        "--scope",
        choices=("read", "write", "admin"),
        default="read",
        help="Token scope (default: read).",
    )
    token_create_parser.add_argument(
        "--db",
        metavar="PATH",
        default=None,
        help="Path to the SQLite database file (defaults to RECIPEINATOR_DB or per-user recipes.db).",
    )

    token_list_parser = token_sub.add_parser(
        "list",
        help="List API tokens without their secrets.",
    )
    token_list_parser.add_argument(
        "--db",
        metavar="PATH",
        default=None,
        help="Path to the SQLite database file (defaults to RECIPEINATOR_DB or per-user recipes.db).",
    )

    token_revoke_parser = token_sub.add_parser(
        "revoke",
        help="Revoke an API token by id.",
    )
    token_revoke_parser.add_argument(
        "id",
        metavar="ID",
        type=int,
        help="API token id to revoke.",
    )
    token_revoke_parser.add_argument(
        "--db",
        metavar="PATH",
        default=None,
        help="Path to the SQLite database file (defaults to RECIPEINATOR_DB or per-user recipes.db).",
    )

    sheet_parser = subparsers.add_parser(
        "sheet",
        help="Sync recipe metadata with a Google Sheet.",
        description="Explicitly check status, push metadata to, or pull changes from a Google Sheet.",
    )
    sheet_sub = sheet_parser.add_subparsers(dest="sheet_command", required=True)

    sheet_status_parser = sheet_sub.add_parser(
        "status",
        help="Show Google Sheet sync configuration and last push time.",
    )
    sheet_status_parser.add_argument(
        "--db",
        metavar="PATH",
        default=None,
        help="Path to the SQLite database file (defaults to RECIPEINATOR_DB or per-user recipes.db).",
    )
    sheet_status_parser.add_argument(
        "--config",
        metavar="FILE",
        default=None,
        help="Path to a TOML configuration file.",
    )

    sheet_push_parser = sheet_sub.add_parser(
        "push",
        help="Push recipe metadata from SQLite to the Google Sheet.",
    )
    sheet_push_parser.add_argument(
        "--db",
        metavar="PATH",
        default=None,
        help="Path to the SQLite database file (defaults to RECIPEINATOR_DB or per-user recipes.db).",
    )
    sheet_push_parser.add_argument(
        "--config",
        metavar="FILE",
        default=None,
        help="Path to a TOML configuration file.",
    )
    sheet_push_parser.add_argument(
        "--force",
        action="store_true",
        help="Overwrite unseen Sheet edits or structural warnings.",
    )

    sheet_pull_parser = sheet_sub.add_parser(
        "pull",
        help="Preview or apply metadata changes from the Google Sheet.",
    )
    sheet_pull_parser.add_argument(
        "--db",
        metavar="PATH",
        default=None,
        help="Path to the SQLite database file (defaults to RECIPEINATOR_DB or per-user recipes.db).",
    )
    sheet_pull_parser.add_argument(
        "--config",
        metavar="FILE",
        default=None,
        help="Path to a TOML configuration file.",
    )
    sheet_pull_parser.add_argument(
        "--accept",
        metavar="ID",
        action="extend",
        nargs="+",
        default=[],
        help="Recipe ID(s) to accept and apply from the Sheet (repeatable).",
    )
    sheet_pull_parser.add_argument(
        "--accept-changes",
        action="store_true",
        help="Accept all non-conflicting change rows (never conflicts).",
    )

    autostart_parser = subparsers.add_parser(
        "autostart",
        help="Install or remove Recipeinator as a macOS launchd agent.",
        description="Manage the per-user macOS LaunchAgent that runs Recipeinator at login.",
    )
    autostart_parser.add_argument(
        "--dry-run",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Print the LaunchAgent plist without writing or loading anything.",
    )
    autostart_sub = autostart_parser.add_subparsers(
        dest="autostart_command", required=True
    )

    autostart_install_parser = autostart_sub.add_parser(
        "install",
        help="Write the LaunchAgent plist and load it with launchctl.",
    )
    autostart_install_parser.add_argument(
        "--dry-run",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Print the LaunchAgent plist without writing or loading anything.",
    )
    autostart_install_parser.add_argument(
        "--python-path",
        "--python",
        dest="python_path",
        metavar="PATH",
        default=None,
        help="Python interpreter for the LaunchAgent (default: current interpreter).",
    )
    autostart_install_parser.add_argument(
        "--db",
        "--db-path",
        dest="db",
        metavar="PATH",
        default=None,
        help="Path to the SQLite database file (defaults to RECIPEINATOR_DB or per-user recipes.db).",
    )
    autostart_install_parser.add_argument(
        "--config",
        "--config-path",
        dest="config",
        metavar="FILE",
        default=None,
        help="Path to a TOML configuration file.",
    )
    autostart_install_parser.add_argument(
        "--media-dir",
        metavar="PATH",
        default=None,
        help="Folder for recipe pictures (defaults to RECIPEINATOR_MEDIA or <db>-media).",
    )
    autostart_install_parser.add_argument(
        "--host",
        default="127.0.0.1",
        help="Address to bind the web server to (default: 127.0.0.1).",
    )
    autostart_install_parser.add_argument(
        "--port",
        type=int,
        default=8000,
        help="Port to listen on (default: 8000).",
    )
    autostart_install_parser.add_argument(
        "--allow-host",
        "--allow-hosts",
        dest="allow_host",
        metavar="NAME",
        action="extend",
        nargs="+",
        default=[],
        help="Additional Host header name(s) to accept.",
    )
    autostart_install_parser.add_argument(
        "--log-path",
        "--log",
        dest="log_path",
        metavar="PATH",
        default=None,
        help="Log file for the service (default: per-user Library/Logs folder).",
    )

    autostart_remove_parser = autostart_sub.add_parser(
        "remove",
        help="Unload the LaunchAgent and delete its plist.",
    )
    autostart_remove_parser.add_argument(
        "--dry-run",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Report the plist that would be removed without changing anything.",
    )

    autostart_status_parser = autostart_sub.add_parser(
        "status",
        help="Report whether the LaunchAgent plist is installed and loaded.",
    )
    autostart_status_parser.add_argument(
        "--dry-run",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Report plist presence without calling launchctl.",
    )

    mcp_parser = subparsers.add_parser(
        "mcp",
        help="Run the MCP server over stdin/stdout.",
        description="Serve agent operations as MCP tools on the local database.",
    )
    mcp_parser.add_argument(
        "--db",
        metavar="PATH",
        default=None,
        help="Path to the SQLite database file (defaults to RECIPEINATOR_DB or per-user recipes.db).",
    )
    mcp_parser.add_argument(
        "--read-only",
        action="store_true",
        help="Only offer read operations.",
    )
    return parser


def _print_summary(report: Report, output_dir: Path) -> None:
    file_count = len({o.source for o in report.outcomes})
    converted = sum(1 for o in report.outcomes if o.kind == "converted")
    awaiting_ai = sum(1 for o in report.outcomes if o.kind == "awaiting_ai")
    skipped = sum(1 for o in report.outcomes if o.kind == "skipped")
    failed = sum(1 for o in report.outcomes if o.kind == "failed")

    lines = [
        f"Files: {file_count}",
        f"Converted: {converted}",
        f"Awaiting AI: {awaiting_ai}",
        f"Skipped (menu plans): {skipped}",
        f"Duplicate groups: {len(report.duplicates)}",
        f"Failed: {failed}",
        f"Report: {output_dir / REPORT_FILENAME}",
    ]
    prompts_dir = output_dir / "prompts"
    if prompts_dir.is_dir():
        lines.append(f"Prompts: {prompts_dir}")

    print("\n".join(lines))


def _print_load_report(report: LoadReport, db_path: Path) -> None:
    counts = report.counts()
    lines = [
        f"Added: {counts['added']}",
        f"Updated: {counts['updated']}",
        f"Unchanged: {counts['unchanged']}",
        f"Conflicts: {counts['conflict']}",
        f"Overwritten: {counts['overwritten']}",
        f"Invalid: {counts['invalid']}",
        f"Duplicates: {counts['duplicate']}",
        f"Database: {db_path}",
    ]
    for item in report.items:
        if item.outcome in ("conflict", "overwritten", "invalid", "duplicate"):
            rid = item.recipe_id or "-"
            lines.append(
                f"{item.outcome}: {item.path.as_posix()} ({rid}): {item.detail}"
            )
    print("\n".join(lines))


def _is_loopback_host(host: str) -> bool:
    cleaned = host.strip().lower()
    if cleaned.startswith("[") and cleaned.endswith("]"):
        cleaned = cleaned[1:-1]
    if cleaned == "localhost":
        return True
    try:
        return ipaddress.ip_address(cleaned).is_loopback
    except ValueError:
        return False


def _build_allowed_hosts(host: str, extra_hosts: Sequence[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []

    def _add(name: str) -> None:
        cleaned = name.strip().lower()
        if cleaned.startswith("[") and cleaned.endswith("]"):
            cleaned = cleaned[1:-1]
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            result.append(cleaned)

    for base in ("127.0.0.1", "localhost", "::1"):
        _add(base)
    for item in extra_hosts:
        _add(item)

    if not _is_loopback_host(host):
        hostname = socket.gethostname().strip()
        if hostname:
            _add(hostname)
            first_label = hostname.split(".", 1)[0]
            if first_label:
                _add(f"{first_label}.local")
        host_clean = host.strip().lower()
        if host_clean.startswith("[") and host_clean.endswith("]"):
            host_clean = host_clean[1:-1]
        if host_clean and host_clean not in ("0.0.0.0", "::"):
            _add(host_clean)

    return result


def _print_serve_banner(host: str, port: int, media_dir: Path | None = None) -> None:
    if _is_loopback_host(host):
        print(f"Open: http://127.0.0.1:{port}/")
        if media_dir is not None:
            print(f"Media: {media_dir}")
        return

    hostname = socket.gethostname().strip()
    first_label = hostname.split(".", 1)[0] if hostname else ""
    lines: list[str] = []
    if hostname:
        lines.append(f"Open: http://{hostname}:{port}/")
        local_name = f"{first_label}.local"
        if first_label and hostname.lower() != local_name.lower():
            lines.append(f"  or: http://{local_name}:{port}/")
    host_clean = host.strip()
    if host_clean.startswith("[") and host_clean.endswith("]"):
        host_clean = host_clean[1:-1]
    if host_clean and host_clean not in ("0.0.0.0", "::"):
        url_host = f"[{host_clean}]" if ":" in host_clean else host_clean
        lines.append(f"  or: http://{url_host}:{port}/")
    if media_dir is not None:
        lines.append(f"Media: {media_dir}")
    lines.append(
        "Warning: Recipeinator has no login; anyone on the network can edit recipes."
    )
    lines.append(
        "To allow another host name (for example a Tailscale name), pass --allow-host NAME."
    )
    print("\n".join(lines))


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point for the recipeinator CLI."""
    parser = _build_parser()
    try:
        args = parser.parse_args(None if argv is None else list(argv))
    except SystemExit as exc:
        if isinstance(exc.code, int):
            return exc.code
        return 0 if exc.code is None else 1

    if args.command == "import":
        input_dir = Path(args.input)
        output_dir = Path(args.output)

        if not input_dir.is_dir():
            _print_error(f"input folder not found: {input_dir}")
            return 2

        if output_dir.exists() and not output_dir.is_dir():
            _print_error(f"output path is not a folder: {output_dir}")
            return 2

        try:
            config = load_config(Path(args.config) if args.config else None)
            overrides: dict[str, object] = {}
            if args.ai is not None:
                overrides["ai_supplier"] = args.ai
            if args.plugins_dir is not None:
                overrides["plugins_dir"] = Path(args.plugins_dir)
            if args.openai_base_url is not None:
                overrides["openai_base_url"] = args.openai_base_url
            if args.openai_model is not None:
                overrides["openai_model"] = args.openai_model
            if overrides:
                config = dataclasses.replace(config, **overrides)

            if config.plugins_dir is not None and not config.plugins_dir.is_dir():
                _print_error(f"plugins folder not found: {config.plugins_dir}")
                return 2

            ai = build_ai(config, output_dir)
        except ConfigError as exc:
            _print_error(str(exc))
            return 2

        try:
            registry = discover(config.plugins_dir)
            report = run_import(input_dir, output_dir, registry, ai)
        except FileExistsError as exc:
            _print_error(str(exc))
            return 2
        except Exception as exc:
            _print_error(f"import stopped: {type(exc).__name__}: {exc}")
            return 1

        _print_summary(report, output_dir)
        return 0

    if args.command == "load":
        folder = Path(args.dir)
        if not folder.is_dir():
            _print_error(f"folder not found: {folder}")
            return 2

        db_path = Path(args.db) if args.db else default_db_path()
        try:
            with open_store(db_path) as st:
                report = load_folder(st, folder, overwrite=args.overwrite)
        except StoreError as exc:
            _print_error(str(exc))
            return 2
        except FileNotFoundError as exc:
            _print_error(str(exc))
            return 2

        _print_load_report(report, db_path)
        return 0

    if args.command == "serve":
        db_path = Path(args.db) if args.db else default_db_path()
        media_dir = Path(args.media_dir) if args.media_dir else None
        hosts = _build_allowed_hosts(args.host, args.allow_host)

        try:
            cfg = load_config(Path(args.config) if args.config else None)
        except ConfigError as exc:
            _print_error(str(exc))
            return 2

        try:
            ai_providers = load_providers(Path(args.config) if args.config else None)
        except ConfigError as exc:
            _print_error(str(exc))
            return 2

        sheet_settings = sheet_mod.settings_from_config(cfg)

        from recipeinator.web import create_app
        import uvicorn

        try:
            app = create_app(
                db_path,
                allowed_hosts=hosts,
                media_dir=media_dir,
                sheet_settings=sheet_settings,
                home_zip=cfg.home_zip,
                render_browser=cfg.browser_path,
                ai_providers=ai_providers,
            )
        except StoreError as exc:
            _print_error(str(exc))
            return 2

        _print_serve_banner(args.host, args.port, app.state.media_dir)
        _ai_phrases = {
            "local": "this computer",
            "network": "a computer on your network",
            "internet": "the internet",
        }
        for _provider in ai_providers:
            _host = provider_host(_provider)
            print(
                f"AI: {_provider.label} -> {_host} "
                f"({_ai_phrases.get(host_kind(_host), 'the internet')})"
            )
        from recipeinator import render as render_for_banner

        try:
            print(f"PDF/PNG: {render_for_banner.find_browser(cfg.browser_path)}")
        except Exception:
            print("PDF/PNG: no Chrome/Edge found (set browser_path)")
        if cfg.home_zip:
            print("Altitude: elevation from saved zip code")
        uvicorn.run(app, host=args.host, port=args.port)
        return 0

    if args.command == "backup":
        dest_dir = Path(args.dest)
        db_path = Path(args.db) if args.db else default_db_path()
        media_dir = Path(args.media_dir) if args.media_dir else None
        try:
            zip_path = create_backup(dest_dir, db_path, media_dir=media_dir)
        except BackupError as exc:
            _print_error(str(exc))
            return 2
        print(zip_path)
        return 0

    if args.command == "export-examples":
        from recipeinator.cookbooks import export_examples

        target = Path(args.file)
        if target.exists():
            _print_error(f"{target} already exists; choose a new file name.")
            return 2
        db_path = Path(args.db) if args.db else default_db_path()
        try:
            with open_store(db_path) as store:
                written = export_examples(store, target)
        except FileExistsError:
            _print_error(f"{target} already exists; choose a new file name.")
            return 2
        except (OSError, StoreError) as exc:
            _print_error(str(exc))
            return 2
        print(f"Wrote {written} example{'s' if written != 1 else ''} to {target}")
        return 0

    if args.command in ("password", "token"):
        db_path = Path(args.db) if args.db else default_db_path()
        try:
            with open_store(db_path) as st:
                if args.command == "password" and args.password_command == "status":
                    if auth_mod.password_enabled(st):
                        print("Password enabled: yes")
                    else:
                        print("Password enabled: no (disabled; no password is set)")
                    return 0

                if args.command == "password" and args.password_command == "clear":
                    auth_mod.clear_password(st)
                    print("Password cleared.")
                    return 0

                if args.command == "password":
                    if args.stdin:
                        password = sys.stdin.readline().rstrip("\r\n")
                    else:
                        password = getpass.getpass("New password: ")
                        confirm = getpass.getpass("Confirm password: ")
                        if password != confirm:
                            _print_error("passwords do not match")
                            return 2
                    try:
                        auth_mod.set_password(st, password)
                    except ValueError as exc:
                        _print_error(str(exc))
                        return 2
                    print("Password set.")
                    return 0

                if args.token_command == "create":
                    try:
                        secret = auth_mod.create_token(st, args.name, args.scope)
                    except ValueError as exc:
                        _print_error(str(exc))
                        return 2
                    print(secret)
                    return 0

                if args.token_command == "list":
                    tokens = auth_mod.list_tokens(st)
                    if not tokens:
                        print("No tokens.")
                    else:
                        for token in tokens:
                            print(
                                f"{token.id}: {token.name} ({token.scope}) "
                                f"created {token.created_at or '-'} "
                                f"last_used {token.last_used or '-'}"
                            )
                    return 0

                if args.token_command == "revoke":
                    if auth_mod.revoke_token(st, args.id):
                        print(f"Revoked token {args.id}.")
                        return 0
                    _print_error(f"token not found: {args.id}")
                    return 2
        except StoreError as exc:
            _print_error(str(exc))
            return 2
        return 2

    if args.command == "sheet":
        try:
            cfg = load_config(Path(args.config) if args.config else None)
        except ConfigError as exc:
            _print_error(str(exc))
            return 2

        settings = sheet_mod.settings_from_config(cfg)
        db_path = Path(args.db) if args.db else default_db_path()

        if args.sheet_command == "status":
            if settings is None:
                print(
                    f"Configured: no\nTab: {cfg.sheet_tab}\nLast push: never"
                )
                return 0
            try:
                with open_store(db_path) as st:
                    last_push = st.sheet_last_push(sheet_mod._sheet_target(settings))
            except StoreError as exc:
                _print_error(str(exc))
                return 2
            print(
                f"Configured: yes\nTab: {settings.tab}\nLast push: {last_push or 'never'}"
            )
            return 0

        if settings is None:
            _print_error(
                "Google Sheet sync is not configured; set sheet_key_file and sheet_id "
                "in config.toml or environment"
            )
            return 2

        if args.sheet_command == "push":
            try:
                with open_store(db_path) as st:
                    client = sheet_mod.SheetClient(
                        settings, sheet_mod.default_transport()
                    )
                    plan, result = sheet_mod._push_with_plan(
                        st, client, force=args.force
                    )
            except StoreError as exc:
                _print_error(str(exc))
                return 2
            except sheet_mod.PushNeedsConfirm as exc:
                for w in exc.plan.warnings:
                    rid_part = f" ({w.recipe_id})" if w.recipe_id else ""
                    print(f"warning [{w.kind}]{rid_part}: {w.message}")
                print(
                    "Push blocked by unseen Sheet edits or warnings. "
                    "Re-run with --force to overwrite."
                )
                return 3
            except sheet_mod.SheetChanged as exc:
                _print_error(str(exc))
                return 3
            except sheet_mod.SheetError as exc:
                _print_error(str(exc))
                return 1

            for w in plan.warnings:
                rid_part = f" ({w.recipe_id})" if w.recipe_id else ""
                print(f"warning [{w.kind}]{rid_part}: {w.message}")
            print(f"Written: {result.written}")
            print(f"Preserved: {result.preserved}")
            return 0

        if args.sheet_command == "pull":
            try:
                with open_store(db_path) as st:
                    client = sheet_mod.SheetClient(
                        settings, sheet_mod.default_transport()
                    )
                    plan = sheet_mod.plan_pull(st, client)

                    if not plan.items:
                        print("No changes found in the Sheet.")
                    else:
                        for item in plan.items:
                            rid_label = item.recipe_id or "(blank)"
                            loc = (
                                f"row {item.sheet_row}"
                                if item.sheet_row
                                else "missing"
                            )
                            print(f"{rid_label} [{item.kind}] ({loc})")
                            for diff in item.diffs:
                                suffix = (
                                    " [conflict]" if diff.side == "conflict" else ""
                                )
                                print(
                                    f"  {diff.column}: {diff.app} -> {diff.sheet}{suffix}"
                                )
                            for reason in item.reasons:
                                print(f"  {reason}")

                    if args.accept or args.accept_changes:
                        to_accept: list[str] = list(args.accept)
                        if args.accept_changes:
                            for item in plan.items:
                                if (
                                    item.kind == "change"
                                    and item.recipe_id is not None
                                ):
                                    to_accept.append(item.recipe_id)
                        result = sheet_mod.apply_pull(st, plan, to_accept)
                        applied_list = (
                            f" ({', '.join(result.applied)})"
                            if result.applied
                            else ""
                        )
                        print(f"Applied: {len(result.applied)}{applied_list}")
                        print(f"Skipped: {len(result.skipped)}")
                        for rid, reason in result.skipped:
                            print(f"  {rid}: {reason}")
            except StoreError as exc:
                _print_error(str(exc))
                return 2
            except sheet_mod.SheetError as exc:
                _print_error(str(exc))
                return 1
            return 0

    if args.command == "autostart":
        dry_run = getattr(args, "dry_run", False)
        if not dry_run and not autostart_mod.is_macos():
            _print_error("autostart is macOS only")
            return 2

        plist_path = autostart_mod.default_plist_path()

        if args.autostart_command == "install":
            python_path = args.python_path or sys.executable or "python3"
            db_path = Path(args.db) if args.db else default_db_path()
            config_path = Path(args.config) if args.config else None
            media_dir = Path(args.media_dir) if args.media_dir else None
            log_path = (
                Path(args.log_path)
                if args.log_path
                else autostart_mod.default_log_path()
            )
            try:
                plist_text = autostart_mod.build_plist(
                    python_path=python_path,
                    db_path=db_path,
                    config_path=config_path,
                    host=args.host,
                    port=args.port,
                    allow_hosts=args.allow_host,
                    log_path=log_path,
                    media_dir=media_dir,
                )
            except (TypeError, ValueError) as exc:
                _print_error(str(exc))
                return 2

            if dry_run:
                sys.stdout.write(plist_text)
                if not plist_text.endswith("\n"):
                    sys.stdout.write("\n")
                return 0

            try:
                autostart_mod.install(
                    plist_path=plist_path,
                    plist_text=plist_text,
                    runner=autostart_mod.default_runner,
                )
            except (autostart_mod.AutostartError, OSError, RuntimeError) as exc:
                _print_error(str(exc))
                return 1
            print(f"Installed: {plist_path}")
            print(f"Label: {autostart_mod.LABEL}")
            return 0

        if args.autostart_command == "remove":
            if dry_run:
                print(f"Would remove: {plist_path}")
                return 0
            try:
                removed = autostart_mod.remove(
                    plist_path=plist_path,
                    runner=autostart_mod.default_runner,
                )
            except (autostart_mod.AutostartError, OSError, RuntimeError) as exc:
                _print_error(str(exc))
                return 1
            if removed:
                print(f"Removed: {plist_path}")
            else:
                print(f"Not installed: {plist_path}")
            return 0

        if args.autostart_command == "status":
            runner = None if dry_run else autostart_mod.default_runner
            try:
                current = autostart_mod.get_status(
                    plist_path=plist_path, runner=runner
                )
            except (autostart_mod.AutostartError, OSError, RuntimeError) as exc:
                _print_error(str(exc))
                return 1
            loaded = (
                "unknown"
                if current.loaded is None
                else ("yes" if current.loaded else "no")
            )
            print(f"Plist: {current.plist_path}")
            print(f"Installed: {'yes' if current.installed else 'no'}")
            print(f"Loaded: {loaded}")
            print(f"Label: {current.label}")
            return 0

        return 2

    if args.command == "mcp":
        from recipeinator.mcp_server import main as mcp_main

        mcp_args: list[str] = []
        if args.db:
            mcp_args.extend(["--db", str(args.db)])
        if getattr(args, "read_only", False):
            mcp_args.append("--read-only")
        return mcp_main(mcp_args)

    return 2
